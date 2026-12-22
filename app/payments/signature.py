"""Webhook signature verification (Stripe-style), pure and unit-tested.

Header:   X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>

* The HMAC proves the body came from someone holding the shared secret (forgery protection).
* `t` is inside the signed message, so an attacker cannot refresh it without the secret.

Replay handling (the last two cases live in service.py):
  1. `t` outside the tolerance window (stale or future)        -> 401 SIGNATURE_TIMESTAMP_OUT_OF_TOLERANCE
  2. byte-identical replay inside the window (same event id
     AND same verified signature as the first delivery)       -> 409 WEBHOOK_REPLAYED
  3. provider re-delivery: same event id, re-signed with a
     fresh `t` (so a different signature)                       -> 200 {"duplicate": true}, not re-applied
"""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import NamedTuple


class VerifiedSignature(NamedTuple):
    timestamp: int
    signature: str  # the v1 value that matched (lower-case hex)


class SignatureError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def compute_signature(secret: str, timestamp: int, raw_body: bytes) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + raw_body, hashlib.sha256).hexdigest()


def build_signature_header(secret: str, raw_body: bytes, timestamp: int | None = None) -> str:
    t = int(time.time()) if timestamp is None else timestamp
    return f"t={t},v1={compute_signature(secret, t, raw_body)}"


def parse_signature_header(header: str | None) -> tuple[int, list[str]]:
    """'t=123,v1=abc[,v1=def]' -> (123, ['abc', 'def']). Unknown schemes (e.g. v0) are ignored."""
    if header is None or not header.strip():
        raise SignatureError(400, "SIGNATURE_MISSING", "X-Signature header is required")
    timestamp: int | None = None
    signatures: list[str] = []
    for part in header.split(","):
        part = part.strip()
        if not part:
            continue
        key, sep, value = part.partition("=")
        if not sep:
            raise SignatureError(400, "SIGNATURE_MALFORMED", "X-Signature must look like t=<unix>,v1=<hex>")
        key, value = key.strip(), value.strip()
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError as exc:
                raise SignatureError(400, "SIGNATURE_MALFORMED", "X-Signature timestamp must be an integer") from exc
        elif key == "v1" and value:
            signatures.append(value.lower())
    if timestamp is None or not signatures:
        raise SignatureError(400, "SIGNATURE_MALFORMED", "X-Signature must contain t=<unix> and v1=<hex>")
    return timestamp, signatures


def verify_signature(
    raw_body: bytes, header: str | None, secret: str, tolerance_seconds: int, now: float | None = None
) -> VerifiedSignature:
    """Return the verified (timestamp, matching v1 signature), or raise SignatureError."""
    timestamp, candidates = parse_signature_header(header)
    expected = compute_signature(secret, timestamp, raw_body)
    matched = next((c for c in candidates if hmac.compare_digest(expected.encode(), c.encode("utf-8", "replace"))), None)
    if matched is None:
        raise SignatureError(401, "SIGNATURE_INVALID", "Webhook signature does not match")
    now = time.time() if now is None else now
    if abs(now - timestamp) > tolerance_seconds:
        raise SignatureError(
            401,
            "SIGNATURE_TIMESTAMP_OUT_OF_TOLERANCE",
            f"Webhook timestamp is more than {tolerance_seconds}s from server time (stale or replayed request)",
        )
    return VerifiedSignature(timestamp, expected)
