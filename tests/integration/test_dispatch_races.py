"""G1: dispatch under concurrency. The invariant under test everywhere:

  * an order is never assigned to two riders
  * a rider never holds more than `capacity` orders (pending offers + active orders)

We hammer the real server with concurrent accepts and then also ask Postgres
directly through /api/eval/invariants.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict
from typing import Any

import pytest

from tests.helpers import (
    accept_offer,
    admin_token,
    create_actors,
    get_offers,
    get_order,
    place_ready_order,
    set_status,
    wait_for_offer,
)
from tests.integration.test_dispatch import Pinger, invariants_ok, north_of, rider_status

pytestmark = pytest.mark.integration


async def test_same_offer_accepted_20_times_concurrently_has_exactly_one_winner(api):
    actors = await create_actors(api, riders=1, restaurants=1, customers=1, spread_km=0.05)
    rider, restaurant = actors["riders"][0], actors["restaurants"][0]
    async with Pinger(api, {rider["id"]: (rider, *north_of(restaurant, 0.2))}):
        order = await place_ready_order(api, actors["customers"][0], restaurant)
        _, offer = await wait_for_offer(api, [rider], order["id"])

        responses = await asyncio.gather(*(accept_offer(api, rider, offer["offer_id"]) for _ in range(20)))
        codes = sorted(r.status_code for r in responses)
        assert codes.count(200) == 1, codes
        assert all(c == 409 for c in codes if c != 200), codes
        assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {"OFFER_NOT_PENDING"}

        assert (await get_order(api, order["id"], rider))["rider_id"] == rider["id"]
        assert (await rider_status(api, rider))["slots_used"] == 1
        await invariants_ok(api)


async def _place_many(api, actors, count: int, concurrency: int = 16) -> list[dict[str, Any]]:
    sem = asyncio.Semaphore(concurrency)

    async def one(i: int) -> dict[str, Any]:
        async with sem:
            return await place_ready_order(
                api, actors["customers"][i % len(actors["customers"])], actors["restaurants"][i % len(actors["restaurants"])]
            )

    return list(await asyncio.gather(*(one(i) for i in range(count))))


async def test_30_riders_80_orders_concurrent_accept_storm(api):
    """Every rider polls and fires 3 duplicate accepts per offer, plus tries to steal other riders' offers."""
    capacity = 2
    actors = await create_actors(api, riders=30, restaurants=4, customers=10, capacity=capacity, spread_km=1.5)
    riders = actors["riders"]
    pinger = Pinger(api, {r["id"]: (r, r["lat"], r["lng"]) for r in riders})

    winners: dict[str, set[str]] = defaultdict(set)  # order_id -> riders that got a 200
    held: dict[str, list[str]] = defaultdict(list)  # rider_id -> orders currently held (client view)
    max_held: dict[str, int] = defaultdict(int)
    seen_offers: list[tuple[str, str]] = []  # (rider_id, offer_id) for theft attempts
    stolen_ok: list[tuple[str, str]] = []
    delivered: set[str] = set()
    max_server_slots = 0

    async with pinger:
        orders = await _place_many(api, actors, 80)
        order_ids = {o["id"] for o in orders}
        deadline = time.monotonic() + 45

        async def rider_loop(rider: dict[str, Any]) -> None:
            rng = random.Random(rider["id"])
            while time.monotonic() < deadline and len(delivered) < len(order_ids):
                for offer in await get_offers(api, rider):
                    seen_offers.append((rider["id"], offer["offer_id"]))
                    burst = await asyncio.gather(*(accept_offer(api, rider, offer["offer_id"]) for _ in range(3)))
                    ok = [r for r in burst if r.status_code == 200]
                    assert len(ok) <= 1, [r.status_code for r in burst]
                    for r in burst:
                        assert r.status_code in (200, 409), r.text
                    if ok:
                        winners[offer["order_id"]].add(rider["id"])
                        held[rider["id"]].append(offer["order_id"])
                        max_held[rider["id"]] = max(max_held[rider["id"]], len(held[rider["id"]]))

                # Adversarial: try to accept an offer that belongs to somebody else.
                foreign = [o for (rid, o) in seen_offers[-50:] if rid != rider["id"]]
                if foreign:
                    theft = await accept_offer(api, rider, rng.choice(foreign))
                    if theft.status_code == 200:
                        stolen_ok.append((rider["id"], theft.json()["order_id"]))

                # Deliver some held orders so slots free up and more offers flow.
                if held[rider["id"]] and rng.random() < 0.6:
                    oid = held[rider["id"]].pop(0)
                    assert (await set_status(api, oid, rider, "PICKED_UP")).status_code == 200
                    assert (await set_status(api, oid, rider, "DELIVERED")).status_code == 200
                    delivered.add(oid)
                await asyncio.sleep(rng.uniform(0.1, 0.3))

        async def watch_capacity() -> None:
            nonlocal max_server_slots
            while time.monotonic() < deadline and len(delivered) < len(order_ids):
                statuses = await asyncio.gather(*(rider_status(api, r) for r in rng_sample(riders, 8)))
                for s in statuses:
                    assert s["slots_used"] <= s["capacity"], s
                    max_server_slots = max(max_server_slots, s["slots_used"])
                await asyncio.sleep(0.5)

        await asyncio.gather(*(rider_loop(r) for r in riders), watch_capacity())

    assert not stolen_ok, f"riders accepted offers that were not theirs: {stolen_ok}"
    double = {oid: rs for oid, rs in winners.items() if len(rs) > 1}
    assert not double, f"double assignment: {double}"
    assert all(v <= capacity for v in max_held.values()), dict(max_held)
    assert max_server_slots <= capacity
    assert set(winners) == order_ids, f"{len(order_ids - set(winners))} orders never assigned"
    assert delivered == order_ids

    # Server-side truth agrees with what riders were told.
    admin = await admin_token(api)
    for oid in rng_sample(sorted(order_ids), 20):
        assert (await get_order(api, oid, admin))["rider_id"] == next(iter(winners[oid]))
    body = await invariants_ok(api)
    assert body["violations"]["orders_with_multiple_accepted_offers"] == []


def rng_sample(items: list[Any], k: int) -> list[Any]:
    return random.sample(items, min(k, len(items)))


async def test_accept_racing_with_expiry_never_has_two_winners(api):
    """Fire accepts just before, at and just after the expiry instant while the worker is expiring the offer."""
    actors = await create_actors(api, riders=1, restaurants=1, customers=1, spread_km=0.05, capacity=3)
    rider, restaurant = actors["riders"][0], actors["restaurants"][0]
    async with Pinger(api, {rider["id"]: (rider, *north_of(restaurant, 0.2))}):
        orders = [await place_ready_order(api, actors["customers"][0], restaurant) for _ in range(3)]

        async def race(order: dict[str, Any], offset: float) -> list[int]:
            _, offer = await wait_for_offer(api, [rider], order["id"], timeout=10)
            await asyncio.sleep(max(0.0, offer["expires_in_seconds"] + offset))
            burst = await asyncio.gather(*(accept_offer(api, rider, offer["offer_id"]) for _ in range(4)))
            return [r.status_code for r in burst]

        results = await asyncio.gather(*(race(o, off) for o, off in zip(orders, (-0.05, 0.0, 0.05), strict=False)))
        for codes in results:
            assert codes.count(200) <= 1, codes
            assert all(c in (200, 409) for c in codes), codes

        await asyncio.sleep(1.0)
        for order in orders:
            current = await get_order(api, order["id"], rider)
            assert current["rider_id"] in (None, rider["id"])
        status = await rider_status(api, rider)
        assert status["slots_used"] <= status["capacity"]
        await invariants_ok(api)


async def test_admin_cancel_racing_with_accept_stays_consistent(api):
    actors = await create_actors(api, riders=4, restaurants=1, customers=2, spread_km=0.05)
    restaurant, riders = actors["restaurants"][0], actors["riders"]
    admin = await admin_token(api)
    pinger = Pinger(api, {r["id"]: (r, *north_of(restaurant, 0.2 + 0.1 * i)) for i, r in enumerate(riders)})

    async with pinger:
        orders = [await place_ready_order(api, actors["customers"][i % 2], restaurant) for i in range(4)]

        async def race(order: dict[str, Any]) -> tuple[int, int]:
            rider, offer = await wait_for_offer(api, riders, order["id"], timeout=10)
            accept, cancel = await asyncio.gather(
                accept_offer(api, rider, offer["offer_id"]),
                set_status(api, order["id"], admin, "CANCELLED", reason="race test"),
            )
            return accept.status_code, cancel.status_code

        outcomes = await asyncio.gather(*(race(o) for o in orders))
        for accept_code, cancel_code in outcomes:
            assert cancel_code == 200, outcomes  # admin may cancel a READY order whether or not it was just assigned
            assert accept_code in (200, 409), outcomes

        for order in orders:
            assert (await get_order(api, order["id"], admin))["status"] == "CANCELLED"
        await asyncio.sleep(0.5)
        for rider in riders:
            status = await rider_status(api, rider)
            assert status["slots_used"] == 0 and status["active_orders"] == [], status
            assert await get_offers(api, rider) == []
        await invariants_ok(api)


async def test_rider_cannot_be_offered_more_than_capacity_under_parallel_dispatch(api):
    """One rider (capacity 2), 6 orders made READY at the same instant: at most 2 outstanding at any time."""
    actors = await create_actors(api, riders=1, restaurants=1, customers=1, spread_km=0.05, capacity=2)
    rider, restaurant, customer = actors["riders"][0], actors["restaurants"][0], actors["customers"][0]
    async with Pinger(api, {rider["id"]: (rider, *north_of(restaurant, 0.2))}):
        orders = await _place_many(api, {"customers": [customer], "restaurants": [restaurant]}, 6, concurrency=6)
        end = time.monotonic() + 4
        while time.monotonic() < end:
            offers, status = await asyncio.gather(get_offers(api, rider), rider_status(api, rider))
            assert len(offers) <= 2 and status["slots_used"] <= 2, (offers, status)
            await asyncio.sleep(0.1)
        assert len({o["id"] for o in orders}) == 6
        await invariants_ok(api)
