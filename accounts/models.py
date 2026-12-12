from decimal import Decimal

from django.contrib.auth.models import AbstractUser
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q


class User(AbstractUser):
    class Role(models.TextChoices):
        USER = "USER", "User"
        PROVIDER = "PROVIDER", "Provider"

    role = models.CharField(max_length=10, choices=Role.choices, default=Role.USER)
    # Provider's current price. Copied onto a session when it starts, so later
    # price changes never affect a running session.
    rate_per_minute = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(role="USER") | Q(rate_per_minute__gt=0),
                name="provider_has_positive_rate",
            ),
        ]

    @property
    def is_customer(self) -> bool:
        return self.role == self.Role.USER

    @property
    def is_provider(self) -> bool:
        return self.role == self.Role.PROVIDER
