from decimal import Decimal
from io import StringIO

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import User


class AuthTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_register_login_with_jwt_and_call_api(self):
        resp = self.client.post(
            "/api/auth/register/", {"username": "alice", "password": "s3cret-pass"}, format="json"
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["role"], "USER")
        self.assertNotIn("password", resp.data)

        tokens = self.client.post(
            "/api/auth/token/", {"username": "alice", "password": "s3cret-pass"}, format="json"
        ).data
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        self.assertEqual(self.client.get("/api/auth/me/").data["username"], "alice")
        self.assertEqual(self.client.get("/api/wallet/").data["balance"], "0.00")

    def test_provider_must_have_a_rate(self):
        resp = self.client.post(
            "/api/auth/register/",
            {"username": "dr", "password": "s3cret-pass", "role": "PROVIDER"},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(
            "/api/auth/register/",
            {
                "username": "dr",
                "password": "s3cret-pass",
                "role": "PROVIDER",
                "rate_per_minute": "50",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201)

    def test_user_rate_is_ignored(self):
        resp = self.client.post(
            "/api/auth/register/",
            {"username": "u", "password": "s3cret-pass", "rate_per_minute": "50"},
            format="json",
        )
        self.assertIsNone(resp.data["rate_per_minute"])


class SeedDemoTests(TestCase):
    @override_settings(DEBUG=True)
    def test_creates_demo_accounts_once_and_funds_alice_through_a_recharge(self):
        call_command("seed_demo", stdout=StringIO())
        call_command("seed_demo", stdout=StringIO())  # second run: no duplicates, no extra money
        self.assertEqual(User.objects.filter(username__in=["alice", "drbob", "drmeera"]).count(), 3)
        alice = User.objects.get(username="alice")
        self.assertEqual(alice.wallet.balance, Decimal("500.00"))
        self.assertEqual(alice.recharges.get().status, "success")
        self.assertTrue(alice.check_password("astro-demo-2468"))

    @override_settings(DEBUG=False)
    def test_refuses_outside_debug_mode(self):
        with self.assertRaises(CommandError):
            call_command("seed_demo", stdout=StringIO())
        self.assertFalse(User.objects.exists())
