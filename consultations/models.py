from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from core.exceptions import InvalidTransition


class Session(models.Model):
    class Status(models.TextChoices):
        UNASSIGNED = "unassigned", "Unassigned"
        ASSIGNED = "assigned", "Assigned"
        ACCEPTED = "accepted_by_provider", "Accepted by provider"
        IN_PROGRESS = "in_progress", "In progress"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    class EndedBy(models.TextChoices):
        USER = "user", "User"
        PROVIDER = "provider", "Provider"
        SYSTEM = "system", "System"

    class EndReason(models.TextChoices):
        USER_ENDED = "user_ended", "Ended by user"
        PROVIDER_ENDED = "provider_ended", "Ended by provider"
        INSUFFICIENT_BALANCE = "insufficient_balance", "Insufficient Balance"
        CANCELLED = "cancelled", "Cancelled before start"

    # The whole state machine: current status -> statuses it may move to.
    # Anything not listed here is an invalid transition (HTTP 400).
    ALLOWED_TRANSITIONS = {
        Status.UNASSIGNED: {Status.ASSIGNED, Status.CANCELLED},
        Status.ASSIGNED: {Status.ACCEPTED, Status.CANCELLED},
        Status.ACCEPTED: {Status.IN_PROGRESS, Status.CANCELLED},
        Status.IN_PROGRESS: {Status.COMPLETED},
        Status.COMPLETED: set(),
        Status.CANCELLED: set(),
    }

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="sessions"
    )
    provider = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="provider_sessions",
        null=True,
        blank=True,
    )
    topic = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.UNASSIGNED)

    # Billing. rate_per_minute is copied from the provider at start and never changes after.
    rate_per_minute = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    billed_minutes = models.PositiveIntegerField(default=0)
    amount_billed = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    talk_seconds = models.PositiveIntegerField(null=True, blank=True)
    ended_by = models.CharField(max_length=10, choices=EndedBy.choices, blank=True)
    end_reason = models.CharField(max_length=24, choices=EndReason.choices, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-id"]
        indexes = [
            # The biller asks for in-progress sessions every 10 s. A partial index holds
            # only those rows, so it stays tiny while finished sessions pile up.
            models.Index(
                fields=["id"], condition=Q(status="in_progress"), name="session_in_progress_idx"
            ),
        ]
        constraints = [
            # A user may have at most one in-progress session, enforced by the DB
            # even if two "start" requests race each other.
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(status="in_progress"),
                name="one_in_progress_session_per_user",
            ),
        ]

    def __str__(self):
        return f"Session #{self.pk} ({self.status})"

    def check_transition(self, new_status: str, action: str) -> None:
        if new_status not in self.ALLOWED_TRANSITIONS[self.status]:
            raise InvalidTransition(
                f"Cannot {action} session #{self.pk}: its status is '{self.status}'."
            )

    def transition_to(self, new_status: str, action: str) -> None:
        self.check_transition(new_status, action)
        self.status = new_status
