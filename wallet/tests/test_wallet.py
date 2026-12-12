from decimal import Decimal

from django.db import IntegrityError, transaction
from django.test import TestCase

from core.exceptions import InsufficientBalance
from core.testing import balance, client_for, make_provider, make_user, post_callback, recharge
from wallet import services
from wallet.models import Wallet


class WalletTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.uc = client_for(self.user)

    def test_every_new_account_gets_an_empty_wallet(self):
        self.assertEqual(self.uc.get("/api/wallet/").data["balance"], "0.00")
        self.assertTrue(Wallet.objects.filter(user=make_provider()).exists())

    def test_debit_refuses_to_go_negative(self):
        recharge(self.user, "10")
        with transaction.atomic(), self.assertRaises(InsufficientBalance):
            services.debit(services.lock_wallet(self.user), Decimal("10.01"), "too much")
        self.assertEqual(balance(self.user), Decimal("10.00"))

    def test_database_rejects_negative_balance_even_if_code_is_bypassed(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Wallet.objects.filter(user=self.user).update(balance=Decimal("-1"))

    def test_ledger_records_every_change(self):
        recharge(self.user, "100")
        rows = self.uc.get("/api/wallet/transactions/").data["results"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "CREDIT")
        self.assertEqual(rows[0]["balance_after"], "100.00")


class RechargeTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.uc = client_for(self.user)

    def _initiate(self, amount="100.00"):
        resp = self.uc.post("/api/wallet/recharges/", {"amount": amount}, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["status"], "pending")
        return resp.data["reference"]

    def _callback(self, ref, status, **kwargs):
        return post_callback(ref, status, **kwargs)

    def test_pending_recharge_does_not_credit(self):
        self._initiate()
        self.assertEqual(balance(self.user), Decimal("0"))

    def test_failed_callback_does_not_credit_and_cannot_later_succeed(self):
        ref = self._initiate()
        self.assertEqual(self._callback(ref, "failed").status_code, 200)
        self.assertEqual(self._callback(ref, "failed").data["already_processed"], True)
        self.assertEqual(self._callback(ref, "success").status_code, 400)
        self.assertEqual(balance(self.user), Decimal("0"))

    def test_success_cannot_be_flipped_to_failed(self):
        ref = self._initiate()
        self._callback(ref, "success")
        self.assertEqual(self._callback(ref, "failed").status_code, 400)
        self.assertEqual(balance(self.user), Decimal("100.00"))

    def test_unknown_reference_and_bad_input(self):
        self.assertEqual(
            self._callback("00000000-0000-0000-0000-000000000000", "success").status_code, 404
        )
        self.assertEqual(self._callback(self._initiate(), "maybe").status_code, 400)
        self.assertEqual(
            self.uc.post("/api/wallet/recharges/", {"amount": "-5"}, format="json").status_code, 400
        )
        self.assertEqual(
            self.uc.post("/api/wallet/recharges/", {"amount": "0"}, format="json").status_code, 400
        )

    def test_providers_cannot_recharge(self):
        resp = client_for(make_provider()).post(
            "/api/wallet/recharges/", {"amount": "10"}, format="json"
        )
        self.assertEqual(resp.status_code, 403)
