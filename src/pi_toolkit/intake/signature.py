"""Webhook signature verification (HMAC-SHA256), same scheme Stripe and Slack use.

The sender and we share a secret. The sender computes
    signature = HMAC_SHA256(secret, f"{timestamp}.{raw_body}")
and sends it in headers. We recompute it: only someone with the secret can produce it.

- We sign the RAW bytes, before JSON parsing: re-serializing JSON can change spacing
  or key order and break the signature.
- The timestamp is part of what's signed, so an attacker who captured a valid request
  can't replay it later: we reject anything older than 5 minutes.
"""

from __future__ import annotations

import hashlib
import hmac
import time

MAX_AGE_SECONDS = 300


class InvalidSignature(Exception):
    pass


def compute_signature(secret: str, timestamp: str, body: bytes) -> str:
    message = timestamp.encode() + b"." + body
    return "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify_signature(
    secret: str,
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    now: float | None = None,
) -> None:
    if not timestamp or not signature:
        raise InvalidSignature("Missing signature headers")
    try:
        sent_at = int(timestamp)
    except ValueError as e:
        raise InvalidSignature("Invalid timestamp") from e
    now = time.time() if now is None else now
    if abs(now - sent_at) > MAX_AGE_SECONDS:
        raise InvalidSignature("Timestamp too old (possible replay)")
    expected = compute_signature(secret, timestamp, body)
    if not hmac.compare_digest(expected, signature):  # constant-time comparison
        raise InvalidSignature("Signature mismatch")
