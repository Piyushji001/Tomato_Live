"""Mock payment provider CLI: sign a payment webhook and send it to a Tomato Live deployment.

Usage:
    python scripts/mock_payment.py --base-url https://your-app.example.com --order-id <uuid> [--amount 447] \
        [--secret whsec_aiopen_r2_test] [--type payment.succeeded] [--event-id evt_123] [--repeat 2] [--replay]

  --repeat N   re-deliver the same event N times, re-signed each time with a different timestamp
               (what a real provider does on retry) -> 1st: applied, rest: 200 {"duplicate": true}
  --replay     then resend the FIRST request byte-for-byte (same t and v1), like an attacker replaying
               a captured request -> 409 WEBHOOK_REPLAYED

If --amount is omitted the order total is fetched with --token (any token allowed to read the order),
otherwise the event is sent without an amount.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
import time
import uuid

import httpx


def sign(secret: str, raw: bytes, timestamp: int) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--order-id", required=True)
    parser.add_argument("--amount", type=float, default=None)
    parser.add_argument("--token", default=None, help="JWT used to look up the order total when --amount is omitted")
    parser.add_argument("--secret", default="whsec_aiopen_r2_test")
    parser.add_argument("--type", default="payment.succeeded", choices=["payment.succeeded", "payment.failed"])
    parser.add_argument("--event-id", default=None)
    parser.add_argument("--repeat", type=int, default=1, help="Re-deliver the same event N times with fresh signatures (idempotency)")
    parser.add_argument("--replay", action="store_true", help="Finally resend the first request byte-for-byte (replay -> 409)")
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    amount = args.amount
    with httpx.Client(timeout=15) as client:
        if amount is None and args.token:
            resp = client.get(f"{base}/api/orders/{args.order_id}", headers={"Authorization": f"Bearer {args.token}"})
            resp.raise_for_status()
            amount = resp.json()["total"]

        data: dict = {"order_id": args.order_id}
        if amount is not None:
            data["amount"] = amount
        event = {"id": args.event_id or f"evt_{uuid.uuid4().hex}", "type": args.type, "data": data}
        raw = json.dumps(event).encode()

        now = int(time.time())
        headers = {"Content-Type": "application/json"}
        first_header = sign(args.secret, raw, now)
        first_ok = True
        for attempt in range(1, args.repeat + 1):
            # each re-delivery gets a different timestamp, hence a different signature
            header = first_header if attempt == 1 else sign(args.secret, raw, now - (attempt - 1))
            resp = client.post(f"{base}/api/payments/webhook", content=raw, headers={**headers, "X-Signature": header})
            print(f"[delivery {attempt}] HTTP {resp.status_code} {resp.text}")
            if attempt == 1:
                first_ok = resp.status_code < 400
        if args.replay:
            resp = client.post(f"{base}/api/payments/webhook", content=raw, headers={**headers, "X-Signature": first_header})
            print(f"[replay] HTTP {resp.status_code} {resp.text}")
        if not first_ok:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
