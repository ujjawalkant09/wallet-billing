"""Run one billing tick for every in-progress session (the cron alternative to Celery beat).

    * * * * * cd /app && python manage.py bill_active_sessions

Running it more often is harmless: billing is idempotent.
"""

from django.core.management.base import BaseCommand

from consultations import services


class Command(BaseCommand):
    help = "Bill all in-progress sessions for minutes that have started but are not yet paid."

    def handle(self, *args, **options):
        result = services.bill_active_sessions()
        self.stdout.write(
            f"Billed {result['billed']} session(s); "
            f"{result['ended']} ended for insufficient balance; "
            f"{result['failed']} failed (logged, retried next run)."
        )
