"""Scheduled billing (Celery task) and live push of session events over WebSocket."""

import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework_simplejwt.tokens import AccessToken

from config.asgi import application
from consultations import services, tasks
from consultations.models import Session
from core.testing import balance, make_provider, make_user
from wallet import services as wallet_services

T0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
ORIGIN = [(b"origin", b"http://localhost")]


def fund(user, amount):
    recharge = wallet_services.initiate_recharge(user, Decimal(amount))
    wallet_services.process_recharge_callback(recharge.reference, "success")


def accepted_session(user, provider):
    session = services.create_session(user)
    services.assign(session, provider)
    return services.accept(session)


class ScheduledBillingTests(TestCase):
    def test_beat_schedule_runs_the_billing_task_frequently(self):
        entry = settings.CELERY_BEAT_SCHEDULE["bill-active-sessions"]
        self.assertEqual(entry["task"], tasks.bill_active_sessions.name)
        self.assertLessEqual(entry["schedule"], 60)

    def test_celery_task_bills_all_active_sessions_idempotently(self):
        user, provider = make_user(), make_provider(rate="50.00")
        fund(user, "1000")
        services.start(accepted_session(user, provider), now=T0)

        from freezegun import freeze_time

        with freeze_time(T0 + timedelta(minutes=2)):
            first = tasks.bill_active_sessions.apply().get()  # runs the task body synchronously
            second = tasks.bill_active_sessions.apply().get()
        self.assertEqual(first, {"billed": 1, "ended": 0, "failed": 0})
        self.assertEqual(second, {"billed": 1, "ended": 0, "failed": 0})
        self.assertEqual(balance(user), Decimal("850.00"))  # 3 minutes, never more


class SessionPushTests(TransactionTestCase):
    def setUp(self):
        self.user = make_user()
        self.provider = make_provider(rate="50.00")
        fund(self.user, "250")  # exactly 5 minutes
        self.session = accepted_session(self.user, self.provider)

    def _url(self, user=None):
        token = AccessToken.for_user(user or self.user)
        return f"/ws/sessions/{self.session.pk}/?token={token}"

    async def test_client_is_told_to_recharge_then_to_hang_up(self):
        user_ws = WebsocketCommunicator(application, self._url(), headers=ORIGIN)
        provider_ws = WebsocketCommunicator(application, self._url(self.provider), headers=ORIGIN)
        self.assertTrue((await user_ws.connect())[0])
        self.assertTrue((await provider_ws.connect())[0])

        await database_sync_to_async(services.start)(self.session, now=T0)
        started = await user_ws.receive_json_from(timeout=3)
        self.assertEqual(started["event"], "session.started")
        self.assertEqual(started["prepaid_minutes_left"], 4)

        await database_sync_to_async(services.bill)(self.session, now=T0 + timedelta(minutes=4))
        billed = await user_ws.receive_json_from(timeout=3)
        self.assertEqual(billed["event"], "session.billed")
        self.assertEqual(billed["prepaid_minutes_left"], 0)
        self.assertIn("Recharge to continue", billed["warning"])

        await database_sync_to_async(services.bill)(self.session, now=T0 + timedelta(minutes=5))
        ended = await user_ws.receive_json_from(timeout=3)
        self.assertEqual(ended["event"], "session.ended")
        self.assertEqual(ended["ended_by"], "system")
        self.assertEqual(ended["end_reason"], "insufficient_balance")

        # The provider got the same events, ending with the hang-up signal.
        events = [(await provider_ws.receive_json_from(timeout=3))["event"] for _ in range(3)]
        self.assertEqual(events, ["session.started", "session.billed", "session.ended"])
        await user_ws.disconnect()
        await provider_ws.disconnect()

    async def test_no_event_is_pushed_when_billing_finds_nothing_due(self):
        ws = WebsocketCommunicator(application, self._url(), headers=ORIGIN)
        await ws.connect()
        await database_sync_to_async(services.start)(self.session, now=T0)
        await ws.receive_json_from(timeout=3)  # session.started
        await database_sync_to_async(services.bill)(self.session, now=T0 + timedelta(seconds=30))
        self.assertTrue(await ws.receive_nothing(timeout=0.3))
        await ws.disconnect()

    async def test_unauthenticated_and_stranger_connections_are_refused(self):
        anon = WebsocketCommunicator(
            application, f"/ws/sessions/{self.session.pk}/", headers=ORIGIN
        )
        connected, code = await anon.connect()
        self.assertFalse(connected)
        self.assertEqual(code, 4401)

        bad = WebsocketCommunicator(
            application, f"/ws/sessions/{self.session.pk}/?token=junk", headers=ORIGIN
        )
        self.assertEqual((await bad.connect())[1], 4401)

        stranger = await database_sync_to_async(make_user)("mallory")
        ws = WebsocketCommunicator(application, self._url(stranger), headers=ORIGIN)
        connected, code = await ws.connect()
        self.assertFalse(connected)
        self.assertEqual(code, 4403)

    async def test_session_state_is_unchanged_by_push_failures(self):
        """Billing must succeed even if pushing fails (e.g. Redis down)."""
        from unittest import mock

        with mock.patch("core.events.get_channel_layer", side_effect=RuntimeError("redis down")):
            await database_sync_to_async(services.start)(self.session, now=T0)
        session = await database_sync_to_async(Session.objects.get)(pk=self.session.pk)
        self.assertEqual(session.status, Session.Status.IN_PROGRESS)
        self.assertEqual(session.billed_minutes, 1)


@unittest.skipUnless(settings.REDIS_URL, "needs Redis (set REDIS_URL)")
class RedisPushTests(TransactionTestCase):
    """Same push path over the real Redis channel layer used in production.

    Regression test: the socket must survive being idle longer than channels_redis's
    5 s blocking read (redis-py 8's default 5 s socket timeout used to kill it).
    """

    def setUp(self):
        self.user = make_user()
        self.provider = make_provider(rate="50.00")
        fund(self.user, "500")
        self.session = accepted_session(self.user, self.provider)
        self.overrides = override_settings(
            CHANNEL_LAYERS={
                "default": {
                    "BACKEND": "channels_redis.core.RedisChannelLayer",
                    "CONFIG": {"hosts": [{"address": settings.REDIS_URL, "socket_timeout": 15}]},
                }
            }
        )
        self.overrides.enable()

    def tearDown(self):
        self.overrides.disable()

    async def test_push_arrives_after_idle_period_over_redis(self):
        token = AccessToken.for_user(self.user)
        ws = WebsocketCommunicator(
            application, f"/ws/sessions/{self.session.pk}/?token={token}", headers=ORIGIN
        )
        self.assertTrue((await ws.connect())[0])
        await asyncio.sleep(7)  # idle longer than the 5 s blocking read
        await database_sync_to_async(services.start)(self.session, now=T0)
        event = await ws.receive_json_from(timeout=5)
        self.assertEqual(event["event"], "session.started")
        await ws.disconnect()
