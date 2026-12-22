#!/usr/bin/env python3
"""Focused black-box checks: concurrent accepts, late accepts and hand-over to the next rider.

1. One offer, 25 concurrent accepts from its rider  -> exactly one 200.
2. Another rider tries to accept someone else's offer -> rejected (4xx), order keeps one rider.
3. Offer left to expire, then accepted late          -> 409 OFFER_EXPIRED, rider NOT assigned,
   and the order moves on to the next rider.
4. Server invariants (GET /api/eval/invariants) are clean.

Needs a server with EVAL_ENABLED=true. With the default 30 s offer timeout the
run takes ~40 s; start the server with OFFER_TIMEOUT_SECONDS=5 for a quick run.

    python scripts/race_check.py --base-url http://localhost:8000
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import random
import sys
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{' - ' + detail if detail else ''}", flush=True)


def sign(secret: str, raw: bytes) -> str:
    t = int(time.time())
    return f"t={t},v1={hmac.new(secret.encode(), f'{t}.'.encode() + raw, hashlib.sha256).hexdigest()}"


def auth(actor: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {actor['token']}"}


def code_of(resp: httpx.Response) -> str:
    try:
        return resp.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return f"HTTP_{resp.status_code}"


async def place_ready(api: httpx.AsyncClient, secret: str, customer: dict, restaurant: dict) -> dict[str, Any]:
    body = {"restaurant_id": restaurant["id"], "items": [{"name": "Masala Dosa", "quantity": 1, "price": 119.0}]}
    r = await api.post("/api/orders", json=body, headers={**auth(customer), "Idempotency-Key": uuid.uuid4().hex})
    assert r.status_code == 201, f"create order: {r.status_code} {r.text}"
    order = r.json()
    event = {"id": f"evt_{uuid.uuid4().hex}", "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": order["total"]}}
    raw = json.dumps(event).encode()
    r = await api.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign(secret, raw), "Content-Type": "application/json"})
    assert r.status_code == 200, f"webhook: {r.status_code} {r.text}"
    for status in ("ACCEPTED", "READY"):
        r = await api.post(f"/api/orders/{order['id']}/status", json={"status": status}, headers=auth(restaurant))
        assert r.status_code == 200, f"{status}: {r.status_code} {r.text}"
    return r.json()


async def find_offer(
    api: httpx.AsyncClient, riders: list[dict], order_id: str, timeout: float, exclude_rider: str | None = None
) -> tuple[dict, dict] | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for rider in riders:
            if rider["id"] == exclude_rider:
                continue
            r = await api.get(f"/api/riders/{rider['id']}/offers", headers=auth(rider))
            if r.status_code == 200:
                for offer in r.json().get("offers", []):
                    if offer["order_id"] == order_id:
                        return rider, offer
        await asyncio.sleep(0.25)
    return None


async def keep_online(api: httpx.AsyncClient, riders: list[dict], stop: asyncio.Event) -> None:
    """Ping every 5 s so riders never hit the 60 s offline cut-off during the check."""
    while not stop.is_set():
        for rider in riders:
            try:
                await api.post(f"/api/riders/{rider['id']}/location", json={"lat": rider["lat"], "lng": rider["lng"]}, headers=auth(rider))
            except httpx.HTTPError:
                pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=5)
        except TimeoutError:
            pass


async def run(args: argparse.Namespace) -> int:
    near = {"lat": round(random.uniform(-50, 50), 5), "lng": round(random.uniform(-170, 170), 5)}
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30, limits=httpx.Limits(max_connections=60)) as api:
        r = await api.post(
            "/api/eval/actors", json={"riders": 2, "restaurants": 1, "customers": 1, "near": near, "rider_capacity": 2, "spread_km": 0.5}
        )
        if r.status_code != 200:
            print(f"POST /api/eval/actors failed: {r.status_code} {r.text[:300]} (EVAL_ENABLED=true?)")
            return 1
        actors = r.json()
        riders, restaurant, customer = actors["riders"], actors["restaurants"][0], actors["customers"][0]
        for rider in riders:
            rider.setdefault("lat", near["lat"])
            rider.setdefault("lng", near["lng"])
        stop = asyncio.Event()
        pinger = asyncio.create_task(keep_online(api, riders, stop))
        try:
            # ---- 1 + 2: concurrent accept storm, and a foreign rider trying to steal the offer
            order1 = await place_ready(api, args.secret, customer, restaurant)
            found = await find_offer(api, riders, order1["id"], timeout=15)
            check("order 1 offered to a rider within 15s", found is not None)
            if found is None:
                return 1
            rider1, offer1 = found
            other = next(r for r in riders if r["id"] != rider1["id"])

            steal = await api.post(f"/api/riders/{other['id']}/offers/{offer1['offer_id']}/accept", headers=auth(other))
            check(
                "another rider cannot accept this rider's offer",
                400 <= steal.status_code < 500,
                f"HTTP {steal.status_code} {code_of(steal)}",
            )

            path = f"/api/riders/{rider1['id']}/offers/{offer1['offer_id']}/accept"
            responses = await asyncio.gather(*[api.post(path, headers=auth(rider1)) for _ in range(args.concurrency)])
            oks = sum(1 for x in responses if x.status_code == 200)
            codes: dict[str, int] = {}
            for x in responses:
                if x.status_code != 200:
                    codes[code_of(x)] = codes.get(code_of(x), 0) + 1
            check(f"{args.concurrency} concurrent accepts -> exactly one 200", oks == 1, f"200s={oks}, others={codes}")

            r = await api.get(f"/api/orders/{order1['id']}", headers=auth(customer))
            check(
                "order 1 assigned to exactly that rider",
                r.status_code == 200 and r.json().get("rider_id") == rider1["id"],
                f"rider_id={r.json().get('rider_id') if r.status_code == 200 else r.status_code}",
            )

            # ---- 3: accept after the timeout
            order2 = await place_ready(api, args.secret, customer, restaurant)
            found = await find_offer(api, riders, order2["id"], timeout=15)
            check("order 2 offered to a rider within 15s", found is not None)
            if found is None:
                return 1
            rider2, offer2 = found
            expires_at = offer2.get("expires_at")
            if expires_at:
                exp = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                wait = max(0.0, (exp - datetime.now(UTC)).total_seconds())
            else:
                wait = float(offer2.get("expires_in_seconds") or 30)
            print(f"       letting offer {offer2['offer_id'][:8]} expire ({wait:.1f}s)...", flush=True)
            await asyncio.sleep(wait + 1.5)
            late = await api.post(f"/api/riders/{rider2['id']}/offers/{offer2['offer_id']}/accept", headers=auth(rider2))
            late_code = code_of(late)
            ok_code = late.status_code == 409 and (
                late_code == "OFFER_EXPIRED"
                or (late_code == "OFFER_NOT_PENDING" and (late.json()["error"].get("details") or {}).get("status") == "EXPIRED")
            )
            check("late accept rejected with 409 OFFER_EXPIRED", ok_code, f"HTTP {late.status_code} {late_code}")

            r = await api.get(f"/api/orders/{order2['id']}", headers=auth(customer))
            rid = r.json().get("rider_id") if r.status_code == 200 else None
            check("late rider was NOT assigned", rid != rider2["id"], f"rider_id={rid}")

            moved = await find_offer(api, riders, order2["id"], timeout=10, exclude_rider=rider2["id"])
            check(
                "expired order moved to the next rider",
                moved is not None,
                f"now offered to {moved[0]['id'][:8]}" if moved else "no new offer seen in 10s",
            )

            # ---- 4: server-side invariants
            r = await api.get("/api/eval/invariants")
            check(
                "server invariants clean",
                r.status_code == 200 and r.json().get("ok") is True,
                json.dumps(r.json().get("violations")) if r.status_code == 200 and not r.json().get("ok") else "",
            )
        finally:
            stop.set()
            await pinger

    failed = [name for name, ok, _ in RESULTS if not ok]
    print("=" * 60)
    print(f"RACE CHECK: {'PASS' if not failed else 'FAIL'} ({len(RESULTS) - len(failed)}/{len(RESULTS)} checks)")
    return 1 if failed else 0


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--secret", default="whsec_aiopen_r2_test")
    p.add_argument("--concurrency", type=int, default=25)
    sys.exit(asyncio.run(run(p.parse_args())))


if __name__ == "__main__":
    main()
