from celery import shared_task

from . import services


@shared_task(name="consultations.tasks.bill_active_sessions")
def bill_active_sessions():
    """Celery beat runs this every BILLING_TICK_SECONDS. Idempotent, so overlaps are harmless."""
    return services.bill_active_sessions()
