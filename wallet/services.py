"""Wallet business logic. Every balance change goes through credit()/debit().

Concurrency rule: a wallet row is always read with SELECT ... FOR UPDATE inside
a transaction before it is changed, so two requests can never both read the
same balance and both spend it. (On PostgreSQL this is a real row lock; SQLite
locks the whole database on write, which is also safe.)
"""

from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core.events import emit
from core.exceptions import DomainError, InsufficientBalance

from .models import RechargeTransaction, Wallet, WalletTransaction


def lock_wallet(user) -> Wallet:
    """Return the user's wallet locked for update. Must run inside transaction.atomic()."""
    return Wallet.objects.select_for_update().get(user=user)


def credit(wallet: Wallet, amount: Decimal, description: str) -> Wallet:
    """Add money to a wallet that the caller has already locked."""
    assert amount > 0, "credit amount must be positive"
    wallet.balance += amount
    wallet.save(update_fields=["balance", "updated_at"])
    WalletTransaction.objects.create(
        wallet=wallet,
        kind=WalletTransaction.Kind.CREDIT,
        amount=amount,
        balance_after=wallet.balance,
        description=description,
    )
    return wallet


def debit(wallet: Wallet, amount: Decimal, description: str) -> Wallet:
    """Take money from a wallet that the caller has already locked. Never goes negative."""
    assert amount > 0, "debit amount must be positive"
    if wallet.balance < amount:
        raise InsufficientBalance(
            f"Wallet balance {wallet.balance} is less than the required {amount}."
        )
    wallet.balance -= amount
    wallet.save(update_fields=["balance", "updated_at"])
    WalletTransaction.objects.create(
        wallet=wallet,
        kind=WalletTransaction.Kind.DEBIT,
        amount=amount,
        balance_after=wallet.balance,
        description=description,
    )
    return wallet


# --- Mock recharge ------------------------------------------------------------


def initiate_recharge(user, amount: Decimal) -> RechargeTransaction:
    """Step 1: create a pending recharge. A real app would redirect to the gateway here."""
    recharge = RechargeTransaction.objects.create(user=user, amount=amount)
    emit("recharge.initiated", user_id=user.pk, reference=recharge.reference, amount=str(amount))
    return recharge


@transaction.atomic
def process_recharge_callback(reference, new_status: str) -> tuple[RechargeTransaction, bool]:
    """Step 2: the (mock) gateway reports the outcome. Safe to call any number of times.

    Returns (recharge, changed). `changed` is False when the callback was a
    duplicate, so the wallet is credited at most once per recharge.

    Why this is safe: the recharge row is locked first, so if two identical
    callbacks arrive at the same moment, the second waits, then sees the status
    is already 'success' and does nothing.
    """
    recharge = RechargeTransaction.objects.select_for_update().get(reference=reference)

    if recharge.status != RechargeTransaction.Status.PENDING:
        if recharge.status == new_status:
            emit("recharge.duplicate_callback", reference=recharge.reference, status=new_status)
            return recharge, False  # duplicate delivery -> no-op
        raise DomainError(
            f"Recharge {reference} is already '{recharge.status}' and cannot become '{new_status}'."
        )

    recharge.status = new_status
    recharge.completed_at = timezone.now()
    recharge.save(update_fields=["status", "completed_at"])

    if new_status == RechargeTransaction.Status.SUCCESS:
        wallet = credit(
            lock_wallet(recharge.user), recharge.amount, f"Recharge {recharge.reference}"
        )
        emit(
            "recharge.credited",
            user_id=recharge.user_id,
            reference=recharge.reference,
            amount=str(recharge.amount),
            balance=str(wallet.balance),
        )
    else:
        emit("recharge.failed", user_id=recharge.user_id, reference=recharge.reference)
    return recharge, True
