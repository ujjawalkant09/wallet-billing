"""Create demo accounts for trying the app locally (debug mode only).

    python manage.py seed_demo

Creates (or resets) one user with a ₹500 wallet and two astrologers. Safe to run
again: existing demo accounts get their password reset; the wallet is topped up
only when empty. The ₹500 goes through the real recharge flow (pending recharge,
then the idempotent callback), so it shows up in the ledger like any recharge.
"""

from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import User
from wallet import services as wallet_services

PASSWORD = "astro-demo-2468"
DEMO_ACCOUNTS = [
    {"username": "alice", "role": User.Role.USER, "rate_per_minute": None},
    {"username": "drbob", "role": User.Role.PROVIDER, "rate_per_minute": Decimal("50.00")},
    {"username": "drmeera", "role": User.Role.PROVIDER, "rate_per_minute": Decimal("20.00")},
]
STARTING_BALANCE = Decimal("500.00")


class Command(BaseCommand):
    help = "Create demo accounts (alice, drbob, drmeera) for local testing. Debug mode only."

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_demo creates accounts with a known password: debug mode only.")

        for spec in DEMO_ACCOUNTS:
            user, created = User.objects.update_or_create(
                username=spec["username"],
                defaults={"role": spec["role"], "rate_per_minute": spec["rate_per_minute"]},
            )
            user.set_password(PASSWORD)
            user.save(update_fields=["password"])
            rate = f" at ₹{spec['rate_per_minute']}/min" if spec["rate_per_minute"] else ""
            self.stdout.write(
                f"{'created' if created else 'reset  '} {user.username} ({user.role}{rate})"
            )

        alice = User.objects.get(username="alice")
        if alice.wallet.balance == 0:
            recharge = wallet_services.initiate_recharge(alice, STARTING_BALANCE)
            wallet_services.process_recharge_callback(recharge.reference, "success")
            self.stdout.write(f"alice's wallet topped up with ₹{STARTING_BALANCE}")

        self.stdout.write(self.style.SUCCESS(f"Password for all demo accounts: {PASSWORD}"))
