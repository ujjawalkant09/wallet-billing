"""Real race-condition tests: many threads hit the same row at the same moment.

These need PostgreSQL (row locks via SELECT ... FOR UPDATE). On SQLite they are
skipped, since SQLite locks the whole database on write and cannot show the race.
Run with:  DATABASE_URL=postgres://... python manage.py test
"""

import threading
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from django.db import connection
from django.test import TransactionTestCase

from consultations import services
from consultations.models import Session
from core.exceptions import DomainError
from core.testing import balance, make_provider, make_user
from wallet import services as wallet_services
from wallet.models import WalletTransaction

THREADS = 10
T0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)


def run_concurrently(fn, n=THREADS):
    """Start n threads that call fn() at the same instant; return (results, errors)."""
    barrier = threading.Barrier(n)
    results, errors = [], []

    def worker():
        try:
            barrier.wait()
            results.append(fn())
        except Exception as exc:  # collected and asserted on by the test
            errors.append(exc)
        finally:
            connection.close()  # each thread has its own DB connection

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results, errors


@unittest.skipUnless(connection.vendor == "postgresql", "row-lock races need PostgreSQL")
class ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = make_user()
        self.provider = make_provider(rate="50.00")

    def _fund(self, amount):
        recharge = wallet_services.initiate_recharge(self.user, Decimal(amount))
        wallet_services.process_recharge_callback(recharge.reference, "success")

    def _accepted_session(self, provider=None):
        session = services.create_session(self.user)
        services.assign(session, provider or self.provider)
        return services.accept(session)

    def test_parallel_duplicate_callbacks_credit_once(self):
        recharge = wallet_services.initiate_recharge(self.user, Decimal("300"))
        results, errors = run_concurrently(
            lambda: wallet_services.process_recharge_callback(recharge.reference, "success")
        )
        self.assertEqual(errors, [])
        self.assertEqual(sum(1 for _, changed in results if changed), 1)
        self.assertEqual(balance(self.user), Decimal("300.00"))

    def test_parallel_billing_of_the_same_minute_charges_once(self):
        self._fund("1000")
        session = services.start(self._accepted_session(), now=T0)
        _, errors = run_concurrently(lambda: services.bill(session, now=T0 + timedelta(seconds=70)))
        self.assertEqual(errors, [])
        self.assertEqual(Session.objects.get(pk=session.pk).billed_minutes, 2)
        self.assertEqual(balance(self.user), Decimal("900.00"))
        self.assertEqual(WalletTransaction.objects.filter(kind="DEBIT").count(), 2)

    def test_parallel_starts_allow_only_one_in_progress_session(self):
        self._fund("1000")
        sessions = [self._accepted_session(make_provider(f"dr_{i}")) for i in range(THREADS)]
        it = iter(sessions)
        lock = threading.Lock()

        def start_next():
            with lock:
                s = next(it)
            return services.start(s, now=T0)

        results, errors = run_concurrently(start_next)
        self.assertEqual(len(results), 1)
        self.assertTrue(all(isinstance(e, DomainError) for e in errors), errors)
        self.assertEqual(Session.objects.filter(status="in_progress").count(), 1)
        self.assertEqual(balance(self.user), Decimal("950.00"))

    def test_parallel_end_and_bill_never_double_charge_or_go_negative(self):
        self._fund("250")
        session = services.start(self._accepted_session(), now=T0)
        later = T0 + timedelta(minutes=7)  # minutes 6 and 7 unaffordable

        def end_or_bill():
            try:
                return services.end(session, Session.EndedBy.USER, now=later)
            except DomainError:
                return services.bill(session, now=later)

        run_concurrently(end_or_bill)
        session.refresh_from_db()
        self.assertEqual(session.status, "completed")
        self.assertEqual(session.billed_minutes, 5)
        self.assertEqual(balance(self.user), Decimal("0.00"))
