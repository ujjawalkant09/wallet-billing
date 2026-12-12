"""Security and reliability fixes from the code review."""

import os
import subprocess
import sys
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.db import OperationalError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from consultations import services
from consultations.models import Session
from core.testing import (
    balance,
    create_accepted_session,
    make_provider,
    make_user,
    post_callback,
    recharge,
)

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def manage(*args, env):
    """Run manage.py in a fresh process with exactly this environment (plus PATH)."""
    return subprocess.run(
        [sys.executable, "manage.py", *args],
        cwd=settings.BASE_DIR,
        env={"PATH": os.environ.get("PATH", ""), **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


class ProductionSettingsTests(SimpleTestCase):
    """Settings fail closed: no dev fallbacks once DEBUG is off."""

    PROD_ENV = {
        "DJANGO_SECRET_KEY": "x" * 20 + "a-long-random-production-secret-key-0123456789",
        "DJANGO_ALLOWED_HOSTS": "api.example.com",
        "RECHARGE_WEBHOOK_SECRET": "whsec-production-value",
        "REDIS_URL": "redis://localhost:6379/9",
    }

    def test_refuses_to_start_when_debug_is_off_and_secrets_are_missing(self):
        result = manage("check", env={})  # DJANGO_DEBUG not set -> DEBUG off
        self.assertNotEqual(result.returncode, 0)
        for name in (
            "DJANGO_SECRET_KEY",
            "DJANGO_ALLOWED_HOSTS",
            "RECHARGE_WEBHOOK_SECRET",
            "REDIS_URL",
        ):
            self.assertIn(name, result.stderr)

    def test_one_missing_secret_is_enough_to_refuse(self):
        env = dict(self.PROD_ENV)
        del env["RECHARGE_WEBHOOK_SECRET"]
        result = manage("check", env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("RECHARGE_WEBHOOK_SECRET", result.stderr)

    def test_deploy_check_is_clean_with_production_settings(self):
        result = manage("check", "--deploy", "--fail-level", "WARNING", env=self.PROD_ENV)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_dev_mode_still_starts_without_secrets(self):
        result = manage("check", env={"DJANGO_DEBUG": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)


@override_settings(CACHES=LOCMEM)
class LoginLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        make_user("alice")

    def _login(self, client, username="alice", password="wrong", **headers):
        return client.post(
            "/api/auth/token/",
            {"username": username, "password": password},
            format="json",
            **headers,
        ).status_code

    def test_faking_x_forwarded_for_does_not_bypass_the_ip_limit(self):
        client = APIClient()
        codes = [
            self._login(client, username=f"u{i}", HTTP_X_FORWARDED_FOR=f"10.0.0.{i}")
            for i in range(11)
        ]
        self.assertEqual(codes[:10], [401] * 10)
        self.assertEqual(codes[10], 429)  # the header is ignored: still one client

    def test_one_account_is_limited_even_from_many_ips(self):
        codes = [self._login(APIClient(REMOTE_ADDR=f"10.1.0.{i}")) for i in range(6)]
        self.assertEqual(codes[:5], [401] * 5)
        self.assertEqual(codes[5], 429)

    def test_username_limit_ignores_case_and_spaces(self):
        variants = ["alice", "ALICE", " Alice", "alice ", "aLiCe", "alice"]
        codes = [
            self._login(APIClient(REMOTE_ADDR=f"10.2.0.{i}"), username=u)
            for i, u in enumerate(variants)
        ]
        self.assertEqual(codes[-1], 429)


class PasswordRuleTests(TestCase):
    def _register(self, username, password):
        return APIClient().post(
            "/api/auth/register/", {"username": username, "password": password}, format="json"
        )

    def test_weak_passwords_are_rejected(self):
        cases = {
            "password123": "too common",
            "84736291056": "all digits",
            "aliceliddell1": "too similar to the username",
        }
        for password, why in cases.items():
            with self.subTest(why=why):
                resp = self._register("aliceliddell", password)
                self.assertEqual(resp.status_code, 400, resp.data)
                self.assertIn("password", resp.data)

    def test_a_strong_password_is_accepted(self):
        self.assertEqual(self._register("aliceliddell", "violet-harbor-71").status_code, 201)


class AtomicRegistrationTests(TestCase):
    def test_no_user_is_left_without_a_wallet(self):
        client = APIClient(raise_request_exception=False)
        with mock.patch(
            "wallet.signals.Wallet.objects.get_or_create", side_effect=OperationalError("db down")
        ):
            resp = client.post(
                "/api/auth/register/",
                {"username": "bob", "password": "violet-harbor-71"},
                format="json",
            )
        self.assertEqual(resp.status_code, 500)
        self.assertFalse(User.objects.filter(username="bob").exists())


class WebhookErrorTests(TestCase):
    def test_rejection_reason_is_logged_not_returned(self):
        with self.assertLogs("wallet.webhook", "WARNING") as logs:
            resp = post_callback("00000000-0000-0000-0000-000000000000", secret="wrong-secret")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(str(resp.data["detail"]), "Invalid webhook signature.")
        self.assertIn("webhook.rejected", logs.output[0])


class BillingRunResilienceTests(TestCase):
    def test_a_database_error_on_one_session_does_not_stop_the_others(self):
        t0 = timezone.now() - timedelta(seconds=70)  # both calls are in minute 2
        ids = []
        for name in ("u1", "u2"):
            user = make_user(name)
            recharge(user, "1000")
            sid = create_accepted_session(user, make_provider(f"dr_{name}"))
            services.start(Session.objects.get(pk=sid), now=t0)
            ids.append(sid)

        real_bill = services.bill

        def flaky_bill(session, now=None):
            if session.pk == ids[0]:
                raise OperationalError("deadlock detected")
            return real_bill(session, now)

        with (
            mock.patch.object(services, "bill", side_effect=flaky_bill),
            self.assertLogs("billing", "ERROR") as logs,
        ):
            result = services.bill_active_sessions()

        self.assertEqual(result, {"billed": 1, "ended": 0, "failed": 1})
        self.assertEqual(logs.records[0].event_data, {"session_id": ids[0]})
        self.assertEqual(
            Session.objects.get(pk=ids[1]).billed_minutes, 2
        )  # the other one was billed
        self.assertEqual(Session.objects.get(pk=ids[0]).billed_minutes, 1)  # retried next tick
        self.assertEqual(balance(User.objects.get(username="u1")), Decimal("950.00"))
