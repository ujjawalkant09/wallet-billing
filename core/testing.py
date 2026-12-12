"""Small helpers shared by the test suites."""

import json
from decimal import Decimal

from rest_framework.test import APIClient

from accounts.models import User
from wallet import webhooks

CALLBACK_URL = "/api/wallet/recharges/callback/"


def post_callback(
    reference, status="success", *, timestamp=None, secret=None, body=None, headers=None
):
    """POST a gateway callback signed exactly like the real gateway would sign it."""
    raw = (
        body
        if body is not None
        else json.dumps({"reference": str(reference), "status": status}).encode()
    )
    signed = webhooks.signed_headers(raw, timestamp=timestamp, secret=secret)
    if headers is not None:
        signed = headers
    meta = {f"HTTP_{k.upper().replace('-', '_')}": v for k, v in signed.items()}
    return APIClient().post(CALLBACK_URL, data=raw, content_type="application/json", **meta)


def make_user(username="alice", **extra) -> User:
    return User.objects.create_user(username=username, password="pass12345", **extra)


def make_provider(username="dr_bob", rate="50.00") -> User:
    return User.objects.create_user(
        username=username,
        password="pass12345",
        role=User.Role.PROVIDER,
        rate_per_minute=Decimal(rate),
    )


def client_for(user) -> APIClient:
    client = APIClient()
    client.force_authenticate(user)
    return client


def balance(user) -> Decimal:
    user.wallet.refresh_from_db()
    return user.wallet.balance


def recharge(user, amount) -> Decimal:
    """Full mock recharge through the API: initiate, then successful callback."""
    resp = client_for(user).post("/api/wallet/recharges/", {"amount": str(amount)}, format="json")
    assert resp.status_code == 201, resp.data
    cb = post_callback(resp.data["reference"], "success")
    assert cb.status_code == 200, cb.data
    return balance(user)


def create_accepted_session(user, provider) -> int:
    """Walk a session through unassigned -> assigned -> accepted_by_provider via the API."""
    uc, pc = client_for(user), client_for(provider)
    sid = uc.post("/api/sessions/", {"topic": "career"}, format="json").data["id"]
    assert (
        uc.post(
            f"/api/sessions/{sid}/assign/", {"provider_id": provider.id}, format="json"
        ).status_code
        == 200
    )
    assert pc.post(f"/api/sessions/{sid}/accept/").status_code == 200
    return sid
