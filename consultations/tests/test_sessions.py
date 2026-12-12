"""Edge cases beyond the required scenarios: state machine, roles, billing maths."""

from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from freezegun import freeze_time

from consultations import services
from consultations.models import Session
from core.exceptions import InvalidTransition
from core.testing import (
    balance,
    client_for,
    create_accepted_session,
    make_provider,
    make_user,
    recharge,
)

T0 = "2026-01-01 10:00:00"


class StateMachineTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.provider = make_provider()
        self.uc, self.pc = client_for(self.user), client_for(self.provider)

    def test_transition_table_rejects_everything_not_listed(self):
        S = Session.Status
        session = Session(user=self.user, pk=1)
        for current, allowed in Session.ALLOWED_TRANSITIONS.items():
            for target in S.values:
                session.status = current
                if target in allowed:
                    session.check_transition(target, "move")
                else:
                    with self.assertRaises(InvalidTransition):
                        session.check_transition(target, "move")

    def test_cannot_accept_before_assignment(self):
        sid = self.uc.post("/api/sessions/", {}, format="json").data["id"]
        # Provider cannot even see an unassigned session that is not theirs.
        self.assertEqual(self.pc.post(f"/api/sessions/{sid}/accept/").status_code, 404)

    def test_cannot_start_before_provider_accepts(self):
        recharge(self.user, "1000")
        sid = self.uc.post("/api/sessions/", {}, format="json").data["id"]
        self.uc.post(
            f"/api/sessions/{sid}/assign/", {"provider_id": self.provider.id}, format="json"
        )
        resp = self.uc.post(f"/api/sessions/{sid}/start/")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data["error"], "invalid_transition")

    def test_cannot_assign_twice_or_assign_a_non_provider(self):
        sid = self.uc.post("/api/sessions/", {}, format="json").data["id"]
        other_user = make_user("carol")
        resp = self.uc.post(
            f"/api/sessions/{sid}/assign/", {"provider_id": other_user.id}, format="json"
        )
        self.assertEqual(resp.status_code, 400)
        self.uc.post(
            f"/api/sessions/{sid}/assign/", {"provider_id": self.provider.id}, format="json"
        )
        resp = self.uc.post(
            f"/api/sessions/{sid}/assign/", {"provider_id": self.provider.id}, format="json"
        )
        self.assertEqual(resp.status_code, 400)

    def test_completed_session_is_terminal(self):
        recharge(self.user, "1000")
        sid = create_accepted_session(self.user, self.provider)
        self.uc.post(f"/api/sessions/{sid}/start/")
        self.uc.post(f"/api/sessions/{sid}/end/")
        for act in ("start", "end", "bill", "cancel"):
            self.assertEqual(self.uc.post(f"/api/sessions/{sid}/{act}/").status_code, 400, act)

    def test_cancel_before_start_and_not_after(self):
        sid = create_accepted_session(self.user, self.provider)
        resp = self.pc.post(f"/api/sessions/{sid}/cancel/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["status"], "cancelled")
        self.assertEqual(resp.data["ended_by"], "provider")

        recharge(self.user, "1000")
        sid2 = create_accepted_session(self.user, self.provider)
        self.uc.post(f"/api/sessions/{sid2}/start/")
        self.assertEqual(self.uc.post(f"/api/sessions/{sid2}/cancel/").status_code, 400)


class RoleAndAccessTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.provider = make_provider()
        self.uc, self.pc = client_for(self.user), client_for(self.provider)

    def test_provider_cannot_create_assign_or_start(self):
        self.assertEqual(self.pc.post("/api/sessions/", {}, format="json").status_code, 403)
        sid = create_accepted_session(self.user, self.provider)
        self.assertEqual(self.pc.post(f"/api/sessions/{sid}/start/").status_code, 403)

    def test_user_cannot_accept(self):
        sid = self.uc.post("/api/sessions/", {}, format="json").data["id"]
        self.uc.post(
            f"/api/sessions/{sid}/assign/", {"provider_id": self.provider.id}, format="json"
        )
        self.assertEqual(self.uc.post(f"/api/sessions/{sid}/accept/").status_code, 403)

    def test_strangers_get_404(self):
        sid = create_accepted_session(self.user, self.provider)
        mallory, other_provider = make_user("mallory"), make_provider("dr_eve")
        self.assertEqual(client_for(mallory).get(f"/api/sessions/{sid}/").status_code, 404)
        self.assertEqual(client_for(mallory).post(f"/api/sessions/{sid}/end/").status_code, 404)
        self.assertEqual(
            client_for(other_provider).post(f"/api/sessions/{sid}/end/").status_code, 404
        )

    def test_anonymous_is_rejected(self):
        from rest_framework.test import APIClient

        self.assertEqual(APIClient().get("/api/sessions/").status_code, 401)


class BillingTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.provider = make_provider(rate="50.00")
        self.uc, self.pc = client_for(self.user), client_for(self.provider)

    def test_only_one_in_progress_session_per_user(self):
        recharge(self.user, "1000")
        sid1 = create_accepted_session(self.user, self.provider)
        sid2 = create_accepted_session(self.user, make_provider("dr_two"))
        self.assertEqual(self.uc.post(f"/api/sessions/{sid1}/start/").status_code, 200)
        resp = self.uc.post(f"/api/sessions/{sid2}/start/")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data["error"], "active_session_exists")
        # After the first ends, the second may start.
        self.uc.post(f"/api/sessions/{sid1}/end/")
        self.assertEqual(self.uc.post(f"/api/sessions/{sid2}/start/").status_code, 200)

    def test_rate_is_frozen_once_session_starts(self):
        recharge(self.user, "1000")
        sid = create_accepted_session(self.user, self.provider)
        with freeze_time(T0) as clock:
            self.uc.post(f"/api/sessions/{sid}/start/")
            self.provider.rate_per_minute = Decimal("500.00")  # provider raises price mid-call
            self.provider.save()
            clock.tick(timedelta(minutes=2))
            resp = self.uc.post(f"/api/sessions/{sid}/end/")
        self.assertEqual(resp.data["rate_per_minute"], "50.00")
        self.assertEqual(balance(self.user), Decimal("850.00"))  # 3 started minutes x 50

    def test_end_settles_minutes_that_were_never_ticked(self):
        recharge(self.user, "1000")
        sid = create_accepted_session(self.user, self.provider)
        with freeze_time(T0) as clock:
            self.uc.post(f"/api/sessions/{sid}/start/")
            clock.tick(timedelta(minutes=3, seconds=10))  # no billing calls in between
            resp = self.pc.post(f"/api/sessions/{sid}/end/")
        self.assertEqual(resp.data["billed_minutes"], 4)
        self.assertEqual(resp.data["ended_by"], "provider")
        self.assertEqual(resp.data["end_reason"], "provider_ended")
        self.assertEqual(balance(self.user), Decimal("800.00"))

    def test_late_billing_charges_what_it_can_then_ends(self):
        """Biller was down for 10 minutes; wallet only covers 6 minutes in total."""
        recharge(self.user, "320")  # 6 x 50 = 300, 20 left
        sid = create_accepted_session(self.user, self.provider)
        with freeze_time(T0) as clock:
            self.uc.post(f"/api/sessions/{sid}/start/")
            clock.tick(timedelta(minutes=10))
            resp = self.uc.post(f"/api/sessions/{sid}/bill/")
        self.assertEqual(resp.data["status"], "completed")
        self.assertEqual(resp.data["billed_minutes"], 6)
        self.assertEqual(resp.data["talk_seconds"], 360)  # paid time, not the 10 unpaid minutes
        self.assertEqual(resp.data["ended_by"], "system")
        self.assertEqual(balance(self.user), Decimal("20.00"))

    def test_user_end_when_last_minute_unaffordable_is_recorded_as_system_end(self):
        recharge(self.user, "250")
        sid = create_accepted_session(self.user, self.provider)
        with freeze_time(T0) as clock:
            self.uc.post(f"/api/sessions/{sid}/start/")
            clock.tick(timedelta(minutes=5, seconds=5))  # minute 6 started, wallet is 0
            resp = self.uc.post(f"/api/sessions/{sid}/end/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["end_reason"], "insufficient_balance")
        self.assertEqual(balance(self.user), Decimal("0.00"))

    def test_fractional_rates_use_exact_decimal_maths(self):
        provider = make_provider("dr_frac", rate="33.33")
        recharge(self.user, "200")
        sid = create_accepted_session(self.user, provider)
        with freeze_time(T0) as clock:
            self.uc.post(f"/api/sessions/{sid}/start/")
            clock.tick(timedelta(minutes=2))
            self.uc.post(f"/api/sessions/{sid}/end/")
        self.assertEqual(balance(self.user), Decimal("100.01"))  # 200 - 3 x 33.33

    def test_management_command_bills_all_active_sessions(self):
        recharge(self.user, "1000")
        sid = create_accepted_session(self.user, self.provider)
        with freeze_time(T0) as clock:
            services.start(Session.objects.get(pk=sid))
            clock.tick(timedelta(minutes=2))
            out = StringIO()
            call_command("bill_active_sessions", stdout=out)
            call_command("bill_active_sessions", stdout=out)  # second run is a no-op
        self.assertEqual(Session.objects.get(pk=sid).billed_minutes, 3)
        self.assertEqual(balance(self.user), Decimal("850.00"))
        self.assertIn("Billed 1 session(s)", out.getvalue())


class RechargeToContinueTests(TestCase):
    """When only the current minute is paid, the API warns the user to recharge."""

    def setUp(self):
        self.user = make_user()
        self.provider = make_provider(rate="50.00")
        self.uc = client_for(self.user)

    def test_warning_then_recharge_mid_session_keeps_session_alive(self):
        recharge(self.user, "290")  # 5 minutes + 40
        sid = create_accepted_session(self.user, self.provider)
        with freeze_time(T0) as clock:
            resp = self.uc.post(f"/api/sessions/{sid}/start/")  # minute 1 paid -> 240
            self.assertEqual(resp.data["prepaid_minutes_left"], 4)
            self.assertIsNone(resp.data["warning"])

            clock.tick(timedelta(minutes=4))
            resp = self.uc.post(f"/api/sessions/{sid}/bill/")  # minute 5 paid -> 40
            self.assertEqual(resp.data["status"], "in_progress")
            self.assertEqual(resp.data["prepaid_minutes_left"], 0)
            self.assertIn("Recharge to continue", resp.data["warning"])

            recharge(self.user, "100")  # user tops up during minute 5 -> 140
            clock.tick(timedelta(minutes=1))
            resp = self.uc.post(f"/api/sessions/{sid}/bill/")  # minute 6 paid -> 90

        self.assertEqual(resp.data["status"], "in_progress")
        self.assertEqual(resp.data["billed_minutes"], 6)
        self.assertEqual(resp.data["prepaid_minutes_left"], 1)
        self.assertIsNone(resp.data["warning"])
        self.assertEqual(balance(self.user), Decimal("90.00"))

    def test_no_live_hints_once_session_is_over(self):
        recharge(self.user, "500")
        sid = create_accepted_session(self.user, self.provider)
        self.uc.post(f"/api/sessions/{sid}/start/")
        resp = self.uc.post(f"/api/sessions/{sid}/end/")
        self.assertIsNone(resp.data["prepaid_minutes_left"])
        self.assertIsNone(resp.data["warning"])
