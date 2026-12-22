#!/usr/bin/env python3
"""Tomato Live load simulator (G2).

Creates actors through the eval hook, then runs a whole city in one process:

* N riders that move continuously, ping their location every --ping-interval
  seconds, poll for offers, sometimes decline or ignore them (to exercise the
  30 s offer timeout), sometimes fire two concurrent accepts for the same offer
  (to stress the race), then ride to the restaurant, mark PICKED_UP, ride to
  the customer and mark DELIVERED.
* M orders spread over --duration-seconds: customer creates the order with an
  Idempotency-Key (and sometimes re-sends it), the mock payment provider sends a
  signed `payment.succeeded` webhook, the restaurant accepts, cooks, marks READY.
* A few SSE trackers subscribe to orders and count the live events they get.

While it runs it keeps a client-side ledger of every successful accept, so at
the end it can prove independently of the server that no order went to two
riders and no rider exceeded capacity. It also asks the server for its own
invariant checks (GET /api/eval/invariants).

Evaluator scenario (100 riders, 300 orders in 2 minutes):
    python scripts/simulate.py --base-url http://localhost:8000 \
        --riders 100 --orders 300 --duration-seconds 120 --speed-kmph 300

Exit code is 1 if any safety violation is found.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import math
import random
import statistics
import sys
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

EARTH_RADIUS_KM = 6371.0088
TERMINAL = {"DELIVERED", "CANCELLED"}

MENU = [
    {"id": "m1", "name": "Margherita Pizza", "price": 249.0},
    {"id": "m2", "name": "Chicken Biryani", "price": 299.0},
    {"id": "m3", "name": "Paneer Butter Masala", "price": 229.0},
    {"id": "m4", "name": "Masala Dosa", "price": 119.0},
    {"id": "m5", "name": "Cold Coffee", "price": 99.0},
]


# --------------------------------------------------------------------------- geometry


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def move_towards(lat: float, lng: float, to_lat: float, to_lng: float, step_km: float) -> tuple[float, float, bool]:
    remaining = haversine_km(lat, lng, to_lat, to_lng)
    if remaining <= step_km or remaining == 0:
        return to_lat, to_lng, True
    frac = step_km / remaining
    return lat + (to_lat - lat) * frac, lng + (to_lng - lng) * frac, False


def bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lng2 - lng1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def random_point_near(lat: float, lng: float, max_km: float) -> tuple[float, float]:
    distance = max_km * math.sqrt(random.random())
    bearing = random.random() * 2 * math.pi
    dlat = (distance / EARTH_RADIUS_KM) * math.cos(bearing)
    dlng = (distance / EARTH_RADIUS_KM) * math.sin(bearing) / max(1e-9, math.cos(math.radians(lat)))
    return lat + math.degrees(dlat), lng + math.degrees(dlng)


# --------------------------------------------------------------------------- helpers


def sign_webhook(secret: str, raw: bytes, t: int | None = None) -> str:
    """X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>"""
    t = int(time.time()) if t is None else t
    digest = hmac.new(secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    return f"t={t},v1={digest}"


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct / 100
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return ordered[int(k)]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def error_code(resp: httpx.Response | None) -> str:
    if resp is None:
        return "TRANSPORT_ERROR"
    try:
        return str(resp.json().get("error", {}).get("code") or f"HTTP_{resp.status_code}")
    except (ValueError, AttributeError):
        return f"HTTP_{resp.status_code}"


# --------------------------------------------------------------------------- HTTP wrapper


class Api:
    """httpx client with bounded concurrency and careful retries.

    Connection failures (request never sent) are always retried. Other transport
    errors and 5xx are retried only for idempotent calls, so we never double-send
    an accept or a status change whose outcome we do not know.
    """

    def __init__(self, base_url: str, max_connections: int) -> None:
        self.client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(20.0, connect=10.0),
            limits=httpx.Limits(max_connections=max_connections, max_keepalive_connections=max_connections),
        )
        self.transport_errors = 0
        self.server_errors = 0
        self.rate_limited = 0
        self.requests = 0

    async def call(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        idempotent: bool = False,
        retries: int = 4,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> httpx.Response | None:
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        for attempt in range(retries + 1):
            self.requests += 1
            try:
                resp = await self.client.request(method, path, headers=hdrs, **kwargs)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                self.transport_errors += 1
                if attempt == retries:
                    return None
                await asyncio.sleep(0.2 * (2**attempt) + random.random() * 0.1)
                continue
            except httpx.TransportError:
                self.transport_errors += 1
                if not idempotent or attempt == retries:
                    return None
                await asyncio.sleep(0.2 * (2**attempt) + random.random() * 0.1)
                continue
            if resp.status_code == 429 and attempt < retries:
                self.rate_limited += 1
                try:
                    wait = float(resp.headers.get("Retry-After", "1"))
                except ValueError:
                    wait = 1.0
                await asyncio.sleep(min(5.0, max(0.2, wait)))
                continue
            if resp.status_code >= 500:
                self.server_errors += 1
                if idempotent and attempt < retries:
                    await asyncio.sleep(0.2 * (2**attempt))
                    continue
            return resp
        return None

    async def aclose(self) -> None:
        await self.client.aclose()


# --------------------------------------------------------------------------- state


@dataclass
class Job:
    order_id: str
    pickup: tuple[float, float]
    dropoff: tuple[float, float]
    picked: bool = False
    failures: int = 0


@dataclass
class Rider:
    id: str
    token: str
    capacity: int
    lat: float
    lng: float
    jobs: dict[str, Job] = field(default_factory=dict)
    seen_offers: set[str] = field(default_factory=set)
    heading: float = 0.0
    wander_target: tuple[float, float] | None = None
    moving: bool = False


@dataclass
class OrderRec:
    id: str
    customer: dict[str, Any]
    restaurant: dict[str, Any]
    total: float
    state: str = "created"  # created | paid | accepted | ready | assigned | picked | delivered | cancelled | failed
    ready_client: float | None = None
    first_offer_client: float | None = None


@dataclass
class Stats:
    orders_requested: int = 0
    orders_created: int = 0
    create_failures: Counter = field(default_factory=Counter)
    idempotent_replays: int = 0
    idempotent_replays_matched: int = 0
    idempotent_replays_mismatched: int = 0
    cancelled_by_customer: int = 0
    payments_ok: int = 0
    payment_failures: Counter = field(default_factory=Counter)
    restaurant_accepted: int = 0
    ready: int = 0
    status_failures: Counter = field(default_factory=Counter)
    offers_seen: int = 0
    offers_ignored: int = 0
    offers_declined: int = 0
    accept_attempts: int = 0
    accept_ok: int = 0
    accept_rejected: Counter = field(default_factory=Counter)
    duplicate_accept_bursts: int = 0
    same_rider_multiple_200: int = 0
    picked_up: int = 0
    delivered: int = 0
    pings_ok: int = 0
    pings_failed: Counter = field(default_factory=Counter)
    sse_connected: int = 0
    sse_errors: Counter = field(default_factory=Counter)
    sse_events: Counter = field(default_factory=Counter)
    sse_location_with_eta: int = 0


# --------------------------------------------------------------------------- simulator


class Simulator:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.api = Api(args.base_url, args.max_connections)
        self.sse_client = httpx.AsyncClient(base_url=args.base_url, timeout=httpx.Timeout(10.0, read=None))
        self.near = tuple(float(x) for x in args.near.split(","))
        self.stats = Stats()
        self.stop = asyncio.Event()
        self.riders: list[Rider] = []
        self.restaurants: list[dict[str, Any]] = []
        self.customers: list[dict[str, Any]] = []
        self.orders: dict[str, OrderRec] = {}
        # client-side safety ledger
        self.assigned: dict[str, set[str]] = defaultdict(set)
        self.active: Counter = Counter()
        self.double_assignments: list[dict[str, Any]] = []
        self.capacity_violations: list[dict[str, Any]] = []
        self.tracker_tasks: list[asyncio.Task] = []
        self.started = time.monotonic()

    # ------------------------------------------------------------------ setup
    async def setup(self) -> None:
        body = {
            "riders": self.args.riders,
            "restaurants": self.args.restaurants,
            "customers": self.args.customers,
            "near": {"lat": self.near[0], "lng": self.near[1]},
            "rider_capacity": self.args.capacity,
            "spread_km": self.args.spread_km,
        }
        resp = await self.api.call("POST", "/api/eval/actors", json=body, idempotent=False, retries=2)
        if resp is None or resp.status_code != 200:
            raise SystemExit(
                f"POST /api/eval/actors failed: {None if resp is None else (resp.status_code, resp.text[:300])}"
                " (is EVAL_ENABLED=true on the server?)"
            )
        data = resp.json()
        for r in data["riders"]:
            lat = r.get("lat", self.near[0])
            lng = r.get("lng", self.near[1])
            if "lat" not in r:
                lat, lng = random_point_near(self.near[0], self.near[1], self.args.spread_km)
            self.riders.append(Rider(id=r["id"], token=r["token"], capacity=int(r.get("capacity", self.args.capacity)), lat=lat, lng=lng))
        self.restaurants = data["restaurants"]
        self.customers = data["customers"]
        print(f"[setup] {len(self.riders)} riders, {len(self.restaurants)} restaurants, {len(self.customers)} customers near {self.near}")

    # ------------------------------------------------------------------ ledger
    def record_assignment(self, order_id: str, rider: Rider) -> bool:
        """Returns True if this is a new assignment for this rider."""
        new = rider.id not in self.assigned[order_id]
        self.assigned[order_id].add(rider.id)
        if len(self.assigned[order_id]) > 1:
            self.double_assignments.append({"order_id": order_id, "riders": sorted(self.assigned[order_id])})
        if new:
            self.active[rider.id] += 1
            if self.active[rider.id] > rider.capacity:
                self.capacity_violations.append({"rider_id": rider.id, "active": self.active[rider.id], "capacity": rider.capacity})
        return new

    # ------------------------------------------------------------------ riders
    async def rider_loop(self, rider: Rider) -> None:
        tick = 0.5
        last = time.monotonic()
        next_ping = last + random.uniform(0, self.args.ping_interval)
        next_poll = last + random.uniform(0, self.args.poll_interval)
        while not self.stop.is_set():
            now = time.monotonic()
            dt, last = now - last, now
            try:
                await self.advance(rider, dt)
                if now >= next_ping:
                    await self.send_ping(rider)
                    next_ping = now + self.args.ping_interval
                if now >= next_poll:
                    if len(rider.jobs) < rider.capacity:
                        await self.poll_offers(rider)
                    next_poll = now + self.args.poll_interval * random.uniform(0.8, 1.2)
            except Exception as exc:  # noqa: BLE001 - keep the rider alive whatever happens
                self.stats.status_failures[f"rider_loop:{type(exc).__name__}"] += 1
            await asyncio.sleep(tick)

    def next_target(self, rider: Rider) -> tuple[tuple[float, float], Job | None, str]:
        pending_pickups = [j for j in rider.jobs.values() if not j.picked]
        if pending_pickups:
            job = min(pending_pickups, key=lambda j: haversine_km(rider.lat, rider.lng, *j.pickup))
            return job.pickup, job, "pickup"
        if rider.jobs:
            job = min(rider.jobs.values(), key=lambda j: haversine_km(rider.lat, rider.lng, *j.dropoff))
            return job.dropoff, job, "deliver"
        if rider.wander_target is None or haversine_km(rider.lat, rider.lng, *rider.wander_target) < 0.01:
            rider.wander_target = random_point_near(self.near[0], self.near[1], self.args.spread_km)
        return rider.wander_target, None, "wander"

    async def advance(self, rider: Rider, dt: float) -> None:
        target, job, action = self.next_target(rider)
        speed = self.args.speed_kmph if job else self.args.speed_kmph * 0.25  # idle riders drift slowly
        step = speed * dt / 3600.0
        if step <= 0:
            return
        rider.heading = bearing_deg(rider.lat, rider.lng, target[0], target[1])
        rider.lat, rider.lng, arrived = move_towards(rider.lat, rider.lng, target[0], target[1], step)
        rider.moving = True
        if not arrived or job is None:
            return
        if action == "pickup":
            ok = await self.change_status(job.order_id, rider.token, "PICKED_UP", job)
            if ok:
                job.picked = True
                self.stats.picked_up += 1
                if job.order_id in self.orders:
                    self.orders[job.order_id].state = "picked"
        else:
            ok = await self.change_status(job.order_id, rider.token, "DELIVERED", job)
            if ok:
                rider.jobs.pop(job.order_id, None)
                self.active[rider.id] -= 1
                self.stats.delivered += 1
                if job.order_id in self.orders:
                    self.orders[job.order_id].state = "delivered"

    async def change_status(self, order_id: str, token: str, status: str, job: Job | None = None) -> bool:
        resp = await self.api.call("POST", f"/api/orders/{order_id}/status", token=token, json={"status": status})
        if resp is not None and resp.status_code == 200:
            return True
        code = error_code(resp)
        # Unknown outcome or a conflict: look at the real status before deciding.
        current = await self.api.call("GET", f"/api/orders/{order_id}", token=token, idempotent=True)
        if current is not None and current.status_code == 200:
            cur = current.json().get("status")
            if cur == status:
                return True
            if cur == "CANCELLED" and job is not None:
                self.drop_job(order_id)
                return False
        self.stats.status_failures[f"{status}:{code}"] += 1
        if job is not None:
            job.failures += 1
            if job.failures >= 5:
                self.drop_job(order_id)
        return False

    def drop_job(self, order_id: str) -> None:
        for rider in self.riders:
            if rider.jobs.pop(order_id, None) is not None:
                self.active[rider.id] -= 1

    async def send_ping(self, rider: Rider) -> None:
        body = {
            "lat": round(rider.lat, 6),
            "lng": round(rider.lng, 6),
            "heading": round(rider.heading, 1),
            "speed": round((self.args.speed_kmph if rider.jobs else self.args.speed_kmph * 0.25) / 3.6, 2),
            "timestamp": int(time.time() * 1000),
        }
        resp = await self.api.call("POST", f"/api/riders/{rider.id}/location", token=rider.token, json=body, idempotent=True, retries=1)
        if resp is not None and resp.status_code in (200, 202):
            self.stats.pings_ok += 1
        else:
            self.stats.pings_failed[error_code(resp)] += 1

    async def poll_offers(self, rider: Rider) -> None:
        resp = await self.api.call("GET", f"/api/riders/{rider.id}/offers", token=rider.token, idempotent=True, retries=1)
        if resp is None or resp.status_code != 200:
            return
        for offer in resp.json().get("offers", []):
            offer_id, order_id = offer["offer_id"], offer["order_id"]
            if offer_id in rider.seen_offers:
                continue
            rider.seen_offers.add(offer_id)
            self.stats.offers_seen += 1
            rec = self.orders.get(order_id)
            if rec is not None and rec.first_offer_client is None:
                rec.first_offer_client = time.time()
            roll = random.random()
            if roll < self.args.ignore_rate:
                self.stats.offers_ignored += 1  # let it expire -> exercises the offer timeout
                continue
            if roll < self.args.ignore_rate + self.args.decline_rate:
                r = await self.api.call("POST", f"/api/riders/{rider.id}/offers/{offer_id}/reject", token=rider.token)
                if r is not None and r.status_code == 200:
                    self.stats.offers_declined += 1
                else:
                    self.stats.accept_rejected[f"reject:{error_code(r)}"] += 1
                continue
            await self.accept(rider, offer)

    async def accept(self, rider: Rider, offer: dict[str, Any]) -> None:
        offer_id, order_id = offer["offer_id"], offer["order_id"]
        burst = 2 if random.random() < self.args.dup_accept_rate else 1
        if burst > 1:
            self.stats.duplicate_accept_bursts += 1
        path = f"/api/riders/{rider.id}/offers/{offer_id}/accept"
        results = await asyncio.gather(*[self.api.call("POST", path, token=rider.token) for _ in range(burst)])
        self.stats.accept_attempts += burst
        oks = [r for r in results if r is not None and r.status_code == 200]
        for r in results:
            if r is not None and r.status_code == 200:
                self.stats.accept_ok += 1
            else:
                self.stats.accept_rejected[error_code(r)] += 1
        if len(oks) > 1:
            self.stats.same_rider_multiple_200 += 1
        won = bool(oks)
        order_json: dict[str, Any] = {}
        if oks:
            try:
                order_json = oks[0].json().get("order") or {}
            except ValueError:
                order_json = {}
        elif any(r is None for r in results):
            # Outcome unknown (timeout): ask the server whether we got it.
            check = await self.api.call("GET", f"/api/orders/{order_id}", token=rider.token, idempotent=True)
            if check is not None and check.status_code == 200 and check.json().get("rider_id") == rider.id:
                won, order_json = True, check.json()
        if not won:
            return
        pickup = order_json.get("pickup") or offer.get("pickup")
        dropoff = order_json.get("dropoff") or offer.get("dropoff")
        if not pickup or not dropoff:
            check = await self.api.call("GET", f"/api/orders/{order_id}", token=rider.token, idempotent=True)
            if check is None or check.status_code != 200:
                self.stats.status_failures["accept:order_lookup_failed"] += 1
                return
            pickup, dropoff = check.json()["pickup"], check.json()["dropoff"]
        if self.record_assignment(order_id, rider):
            rider.jobs[order_id] = Job(order_id, (pickup["lat"], pickup["lng"]), (dropoff["lat"], dropoff["lng"]))
            if order_id in self.orders:
                self.orders[order_id].state = "assigned"

    # ------------------------------------------------------------------ orders
    async def order_flow(self, start_delay: float) -> None:
        await asyncio.sleep(start_delay)
        if self.stop.is_set():
            return
        self.stats.orders_requested += 1
        customer = random.choice(self.customers)
        restaurant = random.choice(self.restaurants)
        items = [
            {"name": m["name"], "item_id": m["id"], "quantity": random.randint(1, 2), "price": m["price"]}
            for m in random.sample(MENU, random.randint(1, 3))
        ]
        body = {"restaurant_id": restaurant["id"], "items": items, "notes": "simulated order"}
        key = f"sim-{uuid.uuid4().hex}"
        headers = {"Idempotency-Key": key}
        resp = await self.api.call("POST", "/api/orders", token=customer["token"], json=body, headers=headers, idempotent=True)
        if resp is None or resp.status_code not in (200, 201):
            self.stats.create_failures[error_code(resp)] += 1
            return
        order = resp.json()
        oid = order["id"]
        rec = OrderRec(id=oid, customer=customer, restaurant=restaurant, total=order["total"])
        self.orders[oid] = rec
        self.stats.orders_created += 1

        if random.random() < self.args.replay_rate:
            self.stats.idempotent_replays += 1
            again = await self.api.call("POST", "/api/orders", token=customer["token"], json=body, headers=headers, idempotent=True)
            if again is not None and again.status_code in (200, 201) and again.json().get("id") == oid:
                self.stats.idempotent_replays_matched += 1
            else:
                self.stats.idempotent_replays_mismatched += 1

        if random.random() < self.args.cancel_rate and await self.change_status(oid, customer["token"], "CANCELLED"):
            rec.state = "cancelled"
            self.stats.cancelled_by_customer += 1
            return

        # Mock payment provider: signed webhook
        event = {"id": f"evt_{uuid.uuid4().hex}", "type": "payment.succeeded", "data": {"order_id": oid, "amount": order["total"]}}
        raw = json.dumps(event).encode()
        pay = await self.api.call(
            "POST",
            "/api/payments/webhook",
            content=raw,
            headers={"X-Signature": sign_webhook(self.args.secret, raw), "Content-Type": "application/json"},
            idempotent=True,
        )
        if pay is None or pay.status_code != 200:
            self.stats.payment_failures[error_code(pay)] += 1
            rec.state = "failed"
            return
        self.stats.payments_ok += 1
        rec.state = "paid"

        accepted = False
        for _ in range(3):
            if await self.change_status(oid, restaurant["token"], "ACCEPTED"):
                accepted = True
                break
            await asyncio.sleep(0.5)
        if not accepted:
            rec.state = "failed"
            return
        rec.state = "accepted"
        self.stats.restaurant_accepted += 1

        await asyncio.sleep(random.uniform(self.args.prep_min, self.args.prep_max))
        if await self.change_status(oid, restaurant["token"], "READY"):
            rec.state = "ready"
            rec.ready_client = time.time()
            self.stats.ready += 1
            if len(self.tracker_tasks) < self.args.trackers:
                self.tracker_tasks.append(asyncio.create_task(self.tracker(oid, customer["token"])))
        else:
            rec.state = "failed"

    # ------------------------------------------------------------------ SSE trackers
    async def tracker(self, order_id: str, token: str) -> None:
        headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
        try:
            async with self.sse_client.stream("GET", f"/api/orders/{order_id}/track", headers=headers) as resp:
                if resp.status_code != 200:
                    self.stats.sse_errors[f"HTTP_{resp.status_code}"] += 1
                    return
                self.stats.sse_connected += 1
                event_type, data_lines = "message", []
                async for line in resp.aiter_lines():
                    if line == "":
                        if data_lines:
                            try:
                                payload = json.loads("\n".join(data_lines))
                            except ValueError:
                                payload = {}
                            # Events are unnamed; their kind is the JSON "type" (snapshot/status/location).
                            kind = payload.get("type") or event_type
                            self.stats.sse_events[kind] += 1
                            if kind == "location" and (payload.get("eta") or {}).get("seconds") is not None:
                                self.stats.sse_location_with_eta += 1
                            if kind == "status" and payload.get("status") in TERMINAL:
                                return
                        event_type, data_lines = "message", []
                    elif line.startswith(":"):
                        continue
                    elif line.startswith("event:"):
                        event_type = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
        except asyncio.CancelledError:
            raise
        except httpx.HTTPError as exc:
            self.stats.sse_errors[type(exc).__name__] += 1

    # ------------------------------------------------------------------ progress / run
    def progress_line(self) -> str:
        states = Counter(o.state for o in self.orders.values())
        elapsed = time.monotonic() - self.started
        return (
            f"[{elapsed:6.1f}s] created={self.stats.orders_created}/{self.args.orders} "
            f"ready={self.stats.ready} assigned~={self.stats.accept_ok - self.stats.same_rider_multiple_200} "
            f"picked={self.stats.picked_up} delivered={self.stats.delivered} "
            f"cancelled={self.stats.cancelled_by_customer} states={dict(states)}"
        )

    def all_done(self, order_tasks: list[asyncio.Task]) -> bool:
        if not all(t.done() for t in order_tasks):
            return False
        return all(o.state in ("delivered", "cancelled", "failed") for o in self.orders.values())

    async def run(self) -> int:
        await self.setup()
        rider_tasks = [asyncio.create_task(self.rider_loop(r)) for r in self.riders]
        spread = max(0.0, self.args.duration_seconds)
        order_tasks = [
            asyncio.create_task(self.order_flow(spread * i / max(1, self.args.orders - 1) if self.args.orders > 1 else 0))
            for i in range(self.args.orders)
        ]
        deadline = self.started + self.args.max_runtime
        last_progress = 0.0
        timed_out = False
        while True:
            await asyncio.sleep(1.0)
            now = time.monotonic()
            if now - last_progress >= 10:
                print(self.progress_line(), flush=True)
                last_progress = now
            if self.all_done(order_tasks):
                break
            if now >= deadline:
                timed_out = True
                print(f"[run] max runtime {self.args.max_runtime}s reached, stopping", flush=True)
                break
        self.stop.set()
        for t in order_tasks + self.tracker_tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*rider_tasks, *order_tasks, *self.tracker_tasks, return_exceptions=True)
        runtime = time.monotonic() - self.started
        return await self.report(runtime, timed_out)

    # ------------------------------------------------------------------ final verification
    async def fetch_final_orders(self) -> dict[str, dict[str, Any]]:
        sem = asyncio.Semaphore(20)
        result: dict[str, dict[str, Any]] = {}

        async def one(rec: OrderRec) -> None:
            async with sem:
                resp = await self.api.call("GET", f"/api/orders/{rec.id}", token=rec.customer["token"], idempotent=True)
                if resp is not None and resp.status_code == 200:
                    result[rec.id] = resp.json()

        await asyncio.gather(*[one(r) for r in self.orders.values()])
        return result

    async def report(self, runtime: float, timed_out: bool) -> int:
        final = await self.fetch_final_orders()
        inv_resp = await self.api.call("GET", "/api/eval/invariants", idempotent=True)
        invariants = inv_resp.json() if inv_resp is not None and inv_resp.status_code == 200 else None

        server_status = Counter(o.get("status") for o in final.values())
        ledger_mismatch = []
        ready_to_offer, ready_to_assign, ready_to_offer_client = [], [], []
        for oid, o in final.items():
            rid = o.get("rider_id")
            if rid and self.assigned.get(oid) and rid not in self.assigned[oid]:
                ledger_mismatch.append({"order_id": oid, "server_rider": rid, "client_riders": sorted(self.assigned[oid])})
            ts = o.get("timestamps") or {}
            ready_at, assigned_at = parse_ts(ts.get("ready_at")), parse_ts(ts.get("assigned_at"))
            if ready_at and assigned_at:
                ready_to_assign.append((assigned_at - ready_at).total_seconds())
            offered = [parse_ts(e.get("at")) for e in (o.get("timeline") or []) if e.get("type") == "OFFERED"]
            offered = [t for t in offered if t]
            if ready_at and offered:
                ready_to_offer.append((min(offered) - ready_at).total_seconds())
            rec = self.orders.get(oid)
            if rec and rec.ready_client and rec.first_offer_client:
                ready_to_offer_client.append(rec.first_offer_client - rec.ready_client)
        pending = {oid: o.get("status") for oid, o in final.items() if o.get("status") not in TERMINAL}

        def fmt(values: list[float]) -> str:
            if not values:
                return "n/a"
            return (
                f"p50={percentile(values, 50):.2f}s p95={percentile(values, 95):.2f}s "
                f"max={max(values):.2f}s mean={statistics.mean(values):.2f}s (n={len(values)})"
            )

        s = self.stats
        violations = len(self.double_assignments) + len(self.capacity_violations) + len(ledger_mismatch) + s.idempotent_replays_mismatched
        invariants_ok = bool(invariants and invariants.get("ok"))
        line = "=" * 72
        print(line)
        print("TOMATO LIVE SIMULATION REPORT")
        print(line)
        print(f"runtime                      {runtime:.1f}s{'  (stopped at --max-runtime)' if timed_out else ''}")
        print(
            f"riders / restaurants / cust  {len(self.riders)} / {len(self.restaurants)} / {len(self.customers)} (capacity {self.args.capacity})"
        )
        print("-- orders")
        print(f"requested / created          {s.orders_requested} / {s.orders_created}   create failures: {dict(s.create_failures) or 0}")
        print(
            f"idempotent replays           {s.idempotent_replays} sent, {s.idempotent_replays_matched} returned the same order, {s.idempotent_replays_mismatched} mismatched"
        )
        print(f"payments ok                  {s.payments_ok}   failures: {dict(s.payment_failures) or 0}")
        print(f"restaurant accepted / ready  {s.restaurant_accepted} / {s.ready}")
        print(f"picked up / delivered        {s.picked_up} / {s.delivered}")
        print(f"cancelled by customer        {s.cancelled_by_customer}")
        print(f"server final status counts   {dict(server_status)}")
        print(f"not finished                 {len(pending)}{' -> ' + str(dict(Counter(pending.values()))) if pending else ''}")
        print(f"status call failures         {dict(s.status_failures) or 0}")
        print("-- dispatch")
        print(
            f"offers seen                  {s.offers_seen}  (ignored to force timeout: {s.offers_ignored}, declined: {s.offers_declined})"
        )
        print(f"accept attempts              {s.accept_attempts}  (duplicate concurrent bursts: {s.duplicate_accept_bursts})")
        print(f"accepts 200                  {s.accept_ok}")
        print(f"accepts rejected (by code)   {dict(s.accept_rejected) or 0}")
        print(f"same rider got 2x200         {s.same_rider_multiple_200}")
        print(f"READY -> first offer (srv)   {fmt(ready_to_offer)}")
        print(f"READY -> offer seen (client) {fmt(ready_to_offer_client)}")
        print(f"READY -> assigned            {fmt(ready_to_assign)}")
        print("-- realtime")
        print(f"pings ok / failed            {s.pings_ok} / {dict(s.pings_failed) or 0}")
        print(f"SSE trackers connected       {s.sse_connected}  errors: {dict(s.sse_errors) or 0}")
        print(f"SSE events received          {dict(s.sse_events) or 0}  (location events with ETA: {s.sse_location_with_eta})")
        print("-- http")
        print(
            f"requests / transport errors  {self.api.requests} / {self.api.transport_errors}   5xx: {self.api.server_errors}   429: {self.api.rate_limited}"
        )
        print("-- SAFETY")
        print(
            f"double assignments (client)  {len(self.double_assignments)}  {self.double_assignments[:5] if self.double_assignments else ''}"
        )
        print(
            f"capacity violations (client) {len(self.capacity_violations)}  {self.capacity_violations[:5] if self.capacity_violations else ''}"
        )
        print(f"server rider != client rider {len(ledger_mismatch)}  {ledger_mismatch[:5] if ledger_mismatch else ''}")
        if invariants is None:
            print(f"server invariants            UNAVAILABLE ({error_code(inv_resp)})")
        else:
            bad = {k: v for k, v in (invariants.get("violations") or {}).items() if v}
            print(
                f"server invariants            {'OK' if invariants_ok else 'FAILED'}  totals={invariants.get('totals')}  {bad if bad else ''}"
            )
        failed = violations > 0 or not invariants_ok
        if self.args.require_all_delivered and pending:
            failed = True
        print(line)
        print("RESULT: " + ("FAIL" if failed else "PASS - zero double assignment, capacity respected"))
        print(line)
        await self.api.aclose()
        await self.sse_client.aclose()
        return 1 if failed else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Tomato Live city simulator (needs EVAL_ENABLED=true on the server)")
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--riders", type=int, default=100)
    p.add_argument("--orders", type=int, default=200)
    p.add_argument("--restaurants", type=int, default=20)
    p.add_argument("--customers", type=int, default=60)
    p.add_argument("--near", default="12.9716,77.5946", help="lat,lng city centre")
    p.add_argument("--spread-km", type=float, default=2.0, help="actors are placed within this radius")
    p.add_argument("--capacity", type=int, default=2)
    p.add_argument("--duration-seconds", type=float, default=60.0, help="orders are created evenly over this window")
    p.add_argument("--ping-interval", type=float, default=5.0)
    p.add_argument("--poll-interval", type=float, default=1.0, help="offer polling interval per rider")
    p.add_argument("--speed-kmph", type=float, default=60.0, help="simulated rider speed (use 200-400 for fast runs)")
    p.add_argument("--decline-rate", type=float, default=0.05)
    p.add_argument("--ignore-rate", type=float, default=0.05, help="offers left to expire (30s timeout)")
    p.add_argument("--dup-accept-rate", type=float, default=0.2, help="fraction of accepts sent twice concurrently")
    p.add_argument("--replay-rate", type=float, default=0.1, help="fraction of orders re-sent with the same Idempotency-Key")
    p.add_argument("--cancel-rate", type=float, default=0.02, help="fraction of orders the customer cancels before paying")
    p.add_argument("--prep-min", type=float, default=2.0)
    p.add_argument("--prep-max", type=float, default=8.0)
    p.add_argument("--trackers", type=int, default=5, help="number of SSE subscribers")
    p.add_argument("--secret", default="whsec_aiopen_r2_test", help="payment webhook secret")
    p.add_argument("--max-runtime", type=float, default=300.0)
    p.add_argument("--max-connections", type=int, default=100)
    p.add_argument("--require-all-delivered", action="store_true", help="also fail if some orders did not finish")
    p.add_argument("--seed", type=int, default=None)
    args = p.parse_args(argv)
    if args.seed is not None:
        random.seed(args.seed)
    return args


def main() -> None:
    args = parse_args()
    try:
        code = asyncio.run(Simulator(args).run())
    except KeyboardInterrupt:
        code = 130
    sys.exit(code)


if __name__ == "__main__":
    main()
