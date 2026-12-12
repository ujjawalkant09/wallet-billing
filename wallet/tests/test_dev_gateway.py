"""The DEBUG-only mock gateway used by the demo UI."""

from decimal import Decimal

from django.test import TestCase, override_settings

from core.testing import balance, client_for, make_provider, make_user

URL = "/api/wallet/dev/gateway/pay/"


class DevGatewayTests(TestCase):
    def setUp(self):
        self.alice = make_user("alice")
        self.client_ = client_for(self.alice)
        self.recharge = self.client_.post("/api/wallet/recharges/", {"amount": "200.00"}).data

    @override_settings(DEBUG=True)
    def test_pays_through_the_signed_callback_once(self):
        body = {"reference": self.recharge["reference"], "status": "success"}
        first = self.client_.post(URL, body)
        second = self.client_.post(URL, body)
        self.assertEqual(first.status_code, 200)
        self.assertFalse(first.data["already_processed"])
        self.assertTrue(second.data["already_processed"])
        self.assertEqual(balance(self.alice), Decimal("200.00"))

    @override_settings(DEBUG=True)
    def test_cannot_pay_someone_elses_recharge(self):
        mallory = client_for(make_user("mallory"))
        res = mallory.post(URL, {"reference": self.recharge["reference"], "status": "success"})
        self.assertEqual(res.status_code, 404)
        self.assertEqual(balance(self.alice), Decimal("0.00"))

    @override_settings(DEBUG=True)
    def test_providers_cannot_use_it(self):
        res = client_for(make_provider()).post(
            URL, {"reference": self.recharge["reference"], "status": "success"}
        )
        self.assertEqual(res.status_code, 403)

    @override_settings(DEBUG=False)
    def test_disabled_outside_debug(self):
        res = self.client_.post(URL, {"reference": self.recharge["reference"], "status": "success"})
        self.assertEqual(res.status_code, 404)
        self.assertEqual(balance(self.alice), Decimal("0.00"))
