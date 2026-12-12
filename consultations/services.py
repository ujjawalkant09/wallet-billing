"""Session lifecycle and per-minute billing.

Billing model: prepaid, per started minute.
  * Minute N covers [started_at + (N-1) min, started_at + N min).
  * A minute is charged the moment it starts, so minute 1 is charged on start.
  * A partly used minute counts as a full minute.
  * session.billed_minutes says how many minutes are paid. Billing only charges
    minutes_started - billed_minutes, so running it twice in the same minute
    charges nothing the second time (idempotent).
  * If a minute has started but the wallet cannot pay for it, the system ends
    the session; the wallet is never made negative.

Locking order (always the same, so no deadlocks): session row, then wallet row.
"""

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.events import emit, session_group
from core.exceptions import ActiveSessionExists, DomainError, InsufficientBalance, InvalidTransition
from wallet.services import debit, lock_wallet

from .models import Session

logger = logging.getLogger("billing")

Status = Session.Status

RECHARGE_WARNING = "Your balance covers only the current minute. Recharge to continue the session."


def prepaid_minutes_left(session: Session, balance) -> int | None:
    """Whole minutes the wallet can still pay for after the current (paid) minute."""
    if session.status != Status.IN_PROGRESS:
        return None
    return int(balance // session.rate_per_minute)


def _publish(session: Session, event: str, balance=None) -> None:
    """Log the event and push it to everyone watching this session (after commit)."""
    data = {
        "session_id": session.pk,
        "user_id": session.user_id,
        "provider_id": session.provider_id,
        "status": session.status,
        "billed_minutes": session.billed_minutes,
        "amount_billed": str(session.amount_billed),
    }
    if session.status == Status.IN_PROGRESS and balance is not None:
        left = prepaid_minutes_left(session, balance)
        data["prepaid_minutes_left"] = left
        data["warning"] = RECHARGE_WARNING if left == 0 else None
    if session.status in (Status.COMPLETED, Status.CANCELLED):
        data.update(
            ended_by=session.ended_by,
            end_reason=session.end_reason,
            talk_seconds=session.talk_seconds,
            ended_at=session.ended_at.isoformat() if session.ended_at else None,
        )
    emit(event, push_to=session_group(session.pk), **data)


def _lock(session: Session) -> Session:
    """Re-read the session from the DB with a row lock. Must run inside transaction.atomic()."""
    # user + provider come in the same query (the API response needs both); only the
    # session row is locked. The wallet is not joined here on purpose: services lock
    # and update it separately, and the response must show its fresh balance.
    return (
        Session.objects.select_related("user", "provider")
        .select_for_update(of=("self",))
        .get(pk=session.pk)
    )


def minutes_started(session: Session, now: datetime) -> int:
    """How many billable minutes have begun since the session started (>= 1)."""
    elapsed = max((now - session.started_at).total_seconds(), 0)
    return int(elapsed // 60) + 1


def _complete(session: Session, ended_by: str, reason: str, ended_at: datetime) -> None:
    session.transition_to(Status.COMPLETED, "end")
    session.ended_at = ended_at
    session.talk_seconds = int((ended_at - session.started_at).total_seconds())
    session.ended_by = ended_by
    session.end_reason = reason


def _bill(session: Session, wallet, now: datetime, event: str = "session.billed") -> Session:
    """Charge every started-but-unpaid minute. Caller holds locks on session and wallet."""
    due = minutes_started(session, now) - session.billed_minutes
    if due <= 0:
        return session  # this minute is already paid -> nothing to do

    rate = session.rate_per_minute
    affordable = min(due, int(wallet.balance // rate))

    if affordable > 0:
        first = session.billed_minutes + 1
        last = session.billed_minutes + affordable
        amount = rate * affordable
        debit(wallet, amount, f"Session #{session.pk}: minutes {first}-{last} @ {rate}/min")
        session.billed_minutes = last
        session.amount_billed += amount

    if affordable < due:
        # A minute has started that the wallet cannot pay for -> system ends the session.
        # Talk time stops where the paid time stops (or now, if that is earlier).
        paid_until = session.started_at + timedelta(minutes=session.billed_minutes)
        _complete(
            session,
            ended_by=Session.EndedBy.SYSTEM,
            reason=Session.EndReason.INSUFFICIENT_BALANCE,
            ended_at=min(now, paid_until),
        )

    session.save()
    if session.status == Status.COMPLETED:
        _publish(session, "session.ended")  # client must hang up now
    elif affordable > 0:
        _publish(session, event, balance=wallet.balance)
    return session


# --- Public actions (one DB transaction each) ---------------------------------


@transaction.atomic
def create_session(user, topic: str = "") -> Session:
    return Session.objects.create(user=user, topic=topic)


@transaction.atomic
def assign(session: Session, provider) -> Session:
    session = _lock(session)
    session.transition_to(Status.ASSIGNED, "assign")
    session.provider = provider
    session.save()
    _publish(session, "session.assigned")
    return session


@transaction.atomic
def accept(session: Session) -> Session:
    session = _lock(session)
    session.transition_to(Status.ACCEPTED, "accept")
    session.save()
    _publish(session, "session.accepted")
    return session


@transaction.atomic
def start(session: Session, now: datetime | None = None) -> Session:
    now = now or timezone.now()
    session = _lock(session)
    session.transition_to(Status.IN_PROGRESS, "start")

    rate = session.provider.rate_per_minute  # snapshot: fixed for the whole session
    wallet = lock_wallet(session.user)  # also serialises concurrent starts by the same user

    if Session.objects.filter(user=session.user, status=Status.IN_PROGRESS).exists():
        raise ActiveSessionExists("You already have a session in progress.")

    required = rate * settings.MIN_BALANCE_MINUTES
    if wallet.balance < required:
        raise InsufficientBalance(
            f"A balance of at least {required} ({settings.MIN_BALANCE_MINUTES} minutes x "
            f"{rate}/min) is needed to start. Current balance: {wallet.balance}."
        )

    session.rate_per_minute = rate
    session.started_at = now
    try:
        with transaction.atomic():  # savepoint, so we can turn the DB error into a 400
            session.save()
    except IntegrityError as exc:
        raise ActiveSessionExists("You already have a session in progress.") from exc

    return _bill(session, wallet, now, event="session.started")  # prepaid: charges minute 1


@transaction.atomic
def bill(session: Session, now: datetime | None = None) -> Session:
    """Periodic billing tick. Safe to call as often as you like."""
    now = now or timezone.now()
    session = _lock(session)
    if session.status != Status.IN_PROGRESS:
        raise InvalidTransition(
            f"Cannot bill session #{session.pk}: its status is '{session.status}'."
        )
    return _bill(session, lock_wallet(session.user), now)


@transaction.atomic
def end(session: Session, ended_by: str, now: datetime | None = None) -> Session:
    """User or provider ends the session. Settles any started minute first."""
    now = now or timezone.now()
    session = _lock(session)
    session.check_transition(Status.COMPLETED, "end")

    _bill(session, lock_wallet(session.user), now)
    if session.status == Status.IN_PROGRESS:  # billing did not already end it
        reason = (
            Session.EndReason.USER_ENDED
            if ended_by == Session.EndedBy.USER
            else Session.EndReason.PROVIDER_ENDED
        )
        _complete(session, ended_by=ended_by, reason=reason, ended_at=now)
        session.save()
        _publish(session, "session.ended")
    return session


@transaction.atomic
def cancel(session: Session, cancelled_by: str, now: datetime | None = None) -> Session:
    """Cancel before the session has started. Nothing is charged."""
    session = _lock(session)
    session.transition_to(Status.CANCELLED, "cancel")
    session.ended_at = now or timezone.now()
    session.ended_by = cancelled_by
    session.end_reason = Session.EndReason.CANCELLED
    session.save()
    _publish(session, "session.ended")
    return session


def bill_active_sessions() -> dict:
    """One billing tick for every in-progress session (Celery beat task / cron command).

    Each session is billed in its own transaction, so one failure can't block the rest.
    """
    billed = ended = failed = 0
    ids = list(Session.objects.filter(status=Status.IN_PROGRESS).values_list("pk", flat=True))
    for pk in ids:
        try:
            session = bill(Session(pk=pk))
        except DomainError:
            continue  # ended by someone else between the query and the lock
        except Exception:
            # Deadlock, lock timeout, dropped connection...: that session's
            # transaction rolled back, so nothing was half-charged. Log it and bill
            # the others; the next tick retries it (billing is idempotent).
            failed += 1
            logger.exception("billing.session_failed", extra={"event_data": {"session_id": pk}})
            continue
        billed += 1
        if session.status == Status.COMPLETED:
            ended += 1
    emit("billing.tick", billed=billed, ended=ended, failed=failed)
    return {"billed": billed, "ended": ended, "failed": failed}
