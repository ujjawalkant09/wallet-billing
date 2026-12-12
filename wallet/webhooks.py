"""HMAC-SHA256 signing for the payment-gateway webhook (same scheme as Stripe's).

The gateway sends two headers:
    X-Webhook-Timestamp: <unix seconds>
    X-Webhook-Signature: <hex HMAC-SHA256 of "<timestamp>.<raw request body>">

Why each piece:
  * HMAC over the *raw body* proves the gateway sent it and that no byte of the
    body was changed. The secret itself never travels over the network.
  * Including the timestamp in the signed data, and rejecting old timestamps,
    stops an attacker from replaying a captured callback later.
  * compare_digest runs in constant time, so timing reveals nothing about the signature.
"""

import hashlib
import hmac
import time

from django.conf import settings

TIMESTAMP_HEADER = "X-Webhook-Timestamp"
SIGNATURE_HEADER = "X-Webhook-Signature"


class InvalidSignature(Exception):
    pass


def sign(body: bytes, timestamp: int, secret: str | None = None) -> str:
    secret = secret or settings.RECHARGE_WEBHOOK_SECRET
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def signed_headers(body: bytes, timestamp: int | None = None, secret: str | None = None) -> dict:
    """Headers a gateway would send with `body` (used by tests and the simulator)."""
    timestamp = int(time.time()) if timestamp is None else timestamp
    return {TIMESTAMP_HEADER: str(timestamp), SIGNATURE_HEADER: sign(body, timestamp, secret)}


def verify(body: bytes, timestamp_header: str | None, signature_header: str | None) -> None:
    """Raise InvalidSignature unless the gateway signed this body within the tolerance window."""
    if not timestamp_header or not signature_header:
        raise InvalidSignature("Missing signature headers.")
    try:
        timestamp = int(timestamp_header)
    except ValueError:
        raise InvalidSignature("Malformed timestamp.") from None
    if abs(time.time() - timestamp) > settings.RECHARGE_WEBHOOK_TOLERANCE_SECONDS:
        raise InvalidSignature("Timestamp outside the allowed window.")
    if not hmac.compare_digest(sign(body, timestamp), signature_header):
        raise InvalidSignature("Signature mismatch.")
