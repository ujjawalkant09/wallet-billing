"""Domain events: one call both logs the event and (optionally) pushes it to clients.

Events are emitted with transaction.on_commit(), so nothing is logged or pushed
for work that is later rolled back, and clients never hear about a state the
database doesn't have.
"""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction

logger = logging.getLogger("events")


def session_group(session_id: int) -> str:
    return f"session_{session_id}"


def emit(event: str, *, push_to: str | None = None, **data) -> None:
    """Log `event` with `data` after commit; if `push_to` names a group, push it over WebSocket."""
    payload = {"event": event, **data}  # built now, so later changes can't alter it

    def _send():
        logger.info(event, extra={"event_data": payload})
        if push_to is None:
            return
        try:
            layer = get_channel_layer()
            if layer is not None:
                async_to_sync(layer.group_send)(
                    push_to, {"type": "session.event", "payload": payload}
                )
        except Exception:  # a push failure must never break billing
            logger.exception(
                "push.failed", extra={"event_data": {"group": push_to, "event": event}}
            )

    transaction.on_commit(_send)
