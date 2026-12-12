"""Pushes live session events to the session's user and provider.

Events (JSON):
  session.started   minute 1 charged, includes prepaid_minutes_left
  session.billed    more minutes charged; includes prepaid_minutes_left and a
                    recharge `warning` when only the current minute is paid
  session.ended     the call must end now (ended_by, end_reason, totals)

The client should hang up the call when it receives session.ended.
"""

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.db.models import Q

from core.events import session_group

from .models import Session

CLOSE_UNAUTHENTICATED = 4401
CLOSE_FORBIDDEN = 4403


class SessionConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        user = self.scope.get("user")
        self.session_id = self.scope["url_route"]["kwargs"]["session_id"]
        if user is None or not user.is_authenticated:
            await self.close(code=CLOSE_UNAUTHENTICATED)
            return
        if not await self._is_participant(user.pk, self.session_id):
            await self.close(code=CLOSE_FORBIDDEN)
            return
        self.group = session_group(self.session_id)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def receive_json(self, content, **kwargs):
        pass  # server -> client only; actions go through the REST API

    async def session_event(self, event):
        """Handler for group_send(..., {"type": "session.event", "payload": {...}})."""
        await self.send_json(event["payload"])

    @database_sync_to_async
    def _is_participant(self, user_id, session_id):
        return Session.objects.filter(
            Q(user_id=user_id) | Q(provider_id=user_id), pk=session_id
        ).exists()
