"""Rate limiting, structured logging and the API schema."""

import json
import logging
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from core.jsonlog import JsonFormatter, request_id_var
from core.testing import client_for, make_user, post_callback

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(CACHES=LOCMEM)
class RateLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        make_user("alice")

    def test_login_is_limited_to_10_per_minute(self):
        client = APIClient()
        # A different username each time, so only the per-IP limit is in play.
        codes = [
            client.post(
                "/api/auth/token/", {"username": f"u{i}", "password": "wrong"}, format="json"
            ).status_code
            for i in range(11)
        ]
        self.assertEqual(codes[:10], [401] * 10)
        self.assertEqual(codes[10], 429)

    def test_limit_counter_resets_with_cache(self):
        client = APIClient()
        for _ in range(11):
            client.post("/api/auth/token/", {"username": "x", "password": "y"}, format="json")
        cache.clear()  # e.g. the minute window passed
        resp = client.post(
            "/api/auth/token/", {"username": "alice", "password": "pass12345"}, format="json"
        )
        self.assertEqual(resp.status_code, 200)


class StructuredLoggingTests(TestCase):
    def test_formatter_emits_one_json_object_with_event_fields_and_request_id(self):
        record = logging.LogRecord(
            "events", logging.INFO, __file__, 1, "recharge.credited", None, None
        )
        record.event_data = {"event": "recharge.credited", "amount": "100.00"}
        token = request_id_var.set("req-123")
        try:
            line = JsonFormatter().format(record)
        finally:
            request_id_var.reset(token)
        entry = json.loads(line)
        self.assertEqual(entry["message"], "recharge.credited")
        self.assertEqual(entry["amount"], "100.00")
        self.assertEqual(entry["request_id"], "req-123")
        self.assertEqual(entry["level"], "INFO")

    def test_every_response_carries_a_request_id_and_reuses_a_safe_incoming_one(self):
        client = client_for(make_user())
        self.assertRegex(client.get("/api/wallet/")["X-Request-ID"], r"^[0-9a-f]{32}$")
        self.assertEqual(
            client.get("/api/wallet/", HTTP_X_REQUEST_ID="trace-42")["X-Request-ID"], "trace-42"
        )
        self.assertNotEqual(
            client.get("/api/wallet/", HTTP_X_REQUEST_ID="bad id\n")["X-Request-ID"], "bad id\n"
        )

    def test_business_events_are_logged_only_after_commit(self):
        user = make_user()
        ref = (
            client_for(user)
            .post("/api/wallet/recharges/", {"amount": "100"}, format="json")
            .data["reference"]
        )
        with (
            self.assertLogs("events", level="INFO") as logs,
            self.captureOnCommitCallbacks(execute=True),
        ):
            post_callback(ref, "success")
        credited = [r for r in logs.records if r.getMessage() == "recharge.credited"]
        self.assertEqual(len(credited), 1)
        self.assertEqual(credited[0].event_data["amount"], "100.00")
        self.assertEqual(Decimal(credited[0].event_data["balance"]), Decimal("100.00"))

    def test_access_log_line_per_request(self):
        with self.assertLogs("http", level="INFO") as logs:
            client_for(make_user()).get("/api/wallet/")
        self.assertEqual(logs.records[0].http["status"], 200)
        self.assertEqual(logs.records[0].http["path"], "/api/wallet/")


class SchemaTests(TestCase):
    def test_openapi_schema_and_docs_are_served(self):
        client = APIClient()
        schema = client.get("/api/schema/?format=json")
        self.assertEqual(schema.status_code, 200)
        paths = json.loads(schema.content)["paths"]
        for path in (
            "/api/sessions/{id}/start/",
            "/api/wallet/recharges/callback/",
            "/api/auth/token/",
        ):
            self.assertIn(path, paths)
        self.assertEqual(client.get("/api/docs/").status_code, 200)
