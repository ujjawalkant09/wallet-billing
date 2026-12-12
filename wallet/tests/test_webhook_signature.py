"""The recharge webhook only accepts callbacks signed with the shared secret."""

import json
import time
from decimal import Decimal

from django.test import TestCase

from core.testing import balance, client_for, make_user, post_callback
from wallet import webhooks


class WebhookSignatureTests(TestCase):
    def setUp(self):
        self.user = make_user()
        resp = client_for(self.user).post(
            "/api/wallet/recharges/", {"amount": "100"}, format="json"
        )
        self.ref = resp.data["reference"]

    def assertRejected(self, send, reason):
        """`send()` must get a generic 403; the specific reason goes to the log only."""
        with self.assertLogs("wallet.webhook", "WARNING") as logs:
            resp = send()
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(str(resp.data["detail"]), "Invalid webhook signature.")
        self.assertIn(reason, logs.records[-1].event_data["reason"])
        self.assertEqual(balance(self.user), Decimal("0"))  # nothing credited

    def test_correctly_signed_callback_is_accepted(self):
        resp = post_callback(self.ref, "success")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["recharge"]["status"], "success")
        self.assertEqual(balance(self.user), Decimal("100.00"))

    def test_signature_with_wrong_secret_is_rejected(self):
        self.assertRejected(lambda: post_callback(self.ref, secret="attacker-guess"), "mismatch")

    def test_tampered_body_is_rejected(self):
        """Signature was made for one body, a different body is sent."""
        original = json.dumps({"reference": self.ref, "status": "failed"}).encode()
        tampered = json.dumps({"reference": self.ref, "status": "success"}).encode()
        self.assertRejected(
            lambda: post_callback(
                self.ref, body=tampered, headers=webhooks.signed_headers(original)
            ),
            "mismatch",
        )

    def test_replayed_old_callback_is_rejected(self):
        stale = int(time.time()) - 301
        self.assertRejected(lambda: post_callback(self.ref, timestamp=stale), "window")

    def test_far_future_timestamp_is_rejected(self):
        self.assertRejected(
            lambda: post_callback(self.ref, timestamp=int(time.time()) + 301), "window"
        )

    def test_missing_or_malformed_headers_are_rejected(self):
        self.assertRejected(lambda: post_callback(self.ref, headers={}), "Missing")
        bad = {webhooks.TIMESTAMP_HEADER: "yesterday", webhooks.SIGNATURE_HEADER: "abc"}
        self.assertRejected(lambda: post_callback(self.ref, headers=bad), "Malformed")

    def test_sign_matches_documented_scheme(self):
        import hashlib
        import hmac

        expected = hmac.new(b"s3cret", b"1700000000.{}", hashlib.sha256).hexdigest()
        self.assertEqual(webhooks.sign(b"{}", 1700000000, secret="s3cret"), expected)
