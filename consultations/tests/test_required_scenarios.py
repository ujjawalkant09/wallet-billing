"""The six test scenarios required by the assignment, end to end through the API.

Rate is 50/min throughout, so the minimum balance to start is 5 x 50 = 250.
Billing is prepaid per started minute: minute 1 is charged on start, minute 2
when the clock reaches 1:00, and so on. Time is frozen with freezegun.
"""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from freezegun import freeze_time

from consultations.models import Session
from core.testing import (
    balance,
    client_for,
    create_accepted_session,
    make_provider,
    make_user,
    post_callback,
    recharge,
)
from wallet.models import RechargeTransaction, WalletTransaction

T0 = "2026-01-01 10:00:00"


class RequiredScenarioTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.provider = make_provider(rate="50.00")
        self.uc = client_for(self.user)
        self.pc = client_for(self.provider)

    # 1. Insufficient balance -------------------------------------------------
    def test_1_cannot_start_with_less_than_five_minutes_of_balance(self):
        recharge(self.user, "249.00")  # one rupee short of 5 x 50
        sid = create_accepted_session(self.user, self.provider)

        resp = self.uc.post(f"/api/sessions/{sid}/start/")

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data["error"], "insufficient_balance")
        session = Session.objects.get(pk=sid)
        self.assertEqual(session.status, Session.Status.ACCEPTED)  # did not start
        self.assertEqual(balance(self.user), Decimal("249.00"))  # nothing charged

    def test_1b_exactly_five_minutes_of_balance_is_enough(self):
        recharge(self.user, "250.00")
        sid = create_accepted_session(self.user, self.provider)
        self.assertEqual(self.uc.post(f"/api/sessions/{sid}/start/").status_code, 200)

    # 2. Happy path ------------------------------------------------------------
    def test_2_happy_path_two_minutes_billed(self):
        self.assertEqual(recharge(self.user, "500.00"), Decimal("500.00"))
        sid = create_accepted_session(self.user, self.provider)

        with freeze_time(T0) as clock:
            resp = self.uc.post(f"/api/sessions/{sid}/start/")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.data["status"], "in_progress")
            self.assertEqual(resp.data["billed_minutes"], 1)  # minute 1 prepaid
            self.assertEqual(balance(self.user), Decimal("450.00"))

            clock.tick(timedelta(seconds=60))  # minute 2 begins
            resp = self.uc.post(f"/api/sessions/{sid}/bill/")
            self.assertEqual(resp.data["billed_minutes"], 2)

            clock.tick(timedelta(seconds=30))  # 1:30 into the call, still minute 2
            resp = self.uc.post(f"/api/sessions/{sid}/end/")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["status"], "completed")
        self.assertEqual(resp.data["ended_by"], "user")
        self.assertEqual(resp.data["end_reason"], "user_ended")
        self.assertEqual(resp.data["billed_minutes"], 2)
        self.assertEqual(Decimal(resp.data["amount_billed"]), Decimal("100.00"))
        self.assertEqual(resp.data["talk_seconds"], 90)
        self.assertEqual(balance(self.user), Decimal("400.00"))  # 500 - 2 x 50

    # 3. Balance runs out -----------------------------------------------------
    def test_3_session_auto_ends_when_next_minute_cannot_be_paid(self):
        # 290 = 5 minutes (250) + 40 left over, the PDF's example.
        recharge(self.user, "290.00")
        sid = create_accepted_session(self.user, self.provider)

        with freeze_time(T0) as clock:
            self.uc.post(f"/api/sessions/{sid}/start/")  # minute 1 -> 240
            clock.tick(timedelta(minutes=4))
            resp = self.uc.post(f"/api/sessions/{sid}/bill/")  # minutes 2-5 -> 40
            self.assertEqual(resp.data["status"], "in_progress")
            self.assertEqual(balance(self.user), Decimal("40.00"))

            clock.tick(timedelta(minutes=1))  # minute 6 starts; 40 < 50
            resp = self.uc.post(f"/api/sessions/{sid}/bill/")

        self.assertEqual(resp.status_code, 200)
        session = Session.objects.get(pk=sid)
        self.assertEqual(session.status, Session.Status.COMPLETED)
        self.assertEqual(session.ended_by, Session.EndedBy.SYSTEM)
        self.assertEqual(session.end_reason, Session.EndReason.INSUFFICIENT_BALANCE)
        self.assertEqual(session.get_end_reason_display(), "Insufficient Balance")
        self.assertEqual(session.billed_minutes, 5)
        self.assertEqual(session.talk_seconds, 300)  # actual paid talk time persisted
        self.assertEqual(balance(self.user), Decimal("40.00"))  # wallet untouched, not negative

    # 4. Invalid state transition ---------------------------------------------
    def test_4_ending_a_session_before_it_starts_returns_400(self):
        sid = create_accepted_session(self.user, self.provider)

        resp = self.uc.post(f"/api/sessions/{sid}/end/")

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data["error"], "invalid_transition")
        self.assertIn("accepted_by_provider", resp.data["detail"])
        self.assertEqual(Session.objects.get(pk=sid).status, Session.Status.ACCEPTED)

    # 5. Duplicate recharge callback -------------------------------------------
    def test_5_same_success_callback_twice_credits_once(self):
        ref = self.uc.post("/api/wallet/recharges/", {"amount": "300.00"}, format="json").data[
            "reference"
        ]

        first = post_callback(ref, "success")  # gateway delivers...
        second = post_callback(ref, "success")  # ...and retries the same event

        self.assertEqual(first.status_code, 200)
        self.assertFalse(first.data["already_processed"])
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.data["already_processed"])
        self.assertEqual(balance(self.user), Decimal("300.00"))
        self.assertEqual(WalletTransaction.objects.filter(kind="CREDIT").count(), 1)
        self.assertEqual(RechargeTransaction.objects.get(reference=ref).status, "success")

    # 6. Duplicate billing ----------------------------------------------------
    def test_6_billing_twice_for_the_same_minute_charges_once(self):
        recharge(self.user, "500.00")
        sid = create_accepted_session(self.user, self.provider)

        with freeze_time(T0) as clock:
            self.uc.post(f"/api/sessions/{sid}/start/")  # minute 1 -> 450
            clock.tick(timedelta(seconds=65))  # inside minute 2
            for _ in range(3):  # three billing calls within the same minute
                resp = self.uc.post(f"/api/sessions/{sid}/bill/")
                self.assertEqual(resp.status_code, 200)
            clock.tick(timedelta(seconds=20))  # still minute 2
            self.pc.post(f"/api/sessions/{sid}/bill/")  # provider triggers billing too

        self.assertEqual(Session.objects.get(pk=sid).billed_minutes, 2)
        self.assertEqual(balance(self.user), Decimal("400.00"))  # exactly 2 x 50
        self.assertEqual(WalletTransaction.objects.filter(kind="DEBIT").count(), 2)
