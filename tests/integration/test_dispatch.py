"""M4: dispatch behaviour (nearest rider, 30 s window -> next rider, late accept, reject, capacity, full flow).

Test env uses OFFER_TIMEOUT_SECONDS=3 and RIDER_OFFLINE_AFTER_SECONDS=5, so a
`Pinger` keeps riders online the way the rider app does in production.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any

import pytest
import redis.asyncio as aioredis

from app import db as app_db
from app import redis_client as app_redis
from app.dispatch.worker import DispatchWorker
from app.redis_client import Keys
from tests.conftest import TEST_DB, TEST_REDIS
from tests.helpers import (
    accept_offer,
    auth,
    create_actors,
    get_offers,
    get_order,
    ping,
    place_ready_order,
    set_status,
    wait_for_offer,
    wait_until,
)

pytestmark = pytest.mark.integration

KM_LAT = 1 / 111.0


def north_of(point: dict[str, float], km: float) -> tuple[float, float]:
    return point["lat"] + km * KM_LAT, point["lng"]


class Pinger:
    """Keeps riders online by pinging their current position every second (the app pings every 5 s)."""

    def __init__(self, api, positions: dict[str, tuple[dict[str, Any], float, float]] | None = None) -> None:
        self.api = api
        self.positions = positions or {}
        self._task: asyncio.Task | None = None

    def place(self, rider: dict[str, Any], lat: float, lng: float) -> None:
        self.positions[rider["id"]] = (rider, lat, lng)

    async def ping_all(self) -> None:
        await asyncio.gather(*(ping(self.api, r, lat, lng) for r, lat, lng in list(self.positions.values())))

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            with contextlib.suppress(Exception):
                await self.ping_all()

    async def __aenter__(self) -> Pinger:
        await self.ping_all()
        self._task = asyncio.create_task(self._run())
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task


async def rider_status(api, rider):
    resp = await api.get(f"/api/riders/{rider['id']}", headers=auth(rider))
    assert resp.status_code == 200, resp.text
    return resp.json()


async def invariants_ok(api) -> dict[str, Any]:
    resp = await api.get("/api/eval/invariants")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True, body
    return body


async def test_nearest_rider_gets_the_offer(api):
    actors = await create_actors(api, riders=3, restaurants=1, customers=1, spread_km=0.05)
    restaurant, (r_far, r_near, r_mid) = actors["restaurants"][0], actors["riders"]
    pinger = Pinger(api)
    for rider, km in ((r_far, 3.0), (r_near, 0.5), (r_mid, 1.5)):
        pinger.place(rider, *north_of(restaurant, km))

    async with pinger:
        order = await place_ready_order(api, actors["customers"][0], restaurant)
        rider, offer = await wait_for_offer(api, actors["riders"], order["id"])
        assert rider["id"] == r_near["id"]
        assert offer["distance_km"] == pytest.approx(0.5, abs=0.1)
        assert {"offer_id", "order_id", "expires_at", "expires_in_seconds", "pickup", "dropoff"} <= set(offer)
        assert 0 < offer["expires_in_seconds"] <= 3.0
        # Only one rider is ever asked at a time.
        assert await get_offers(api, r_far) == [] and await get_offers(api, r_mid) == []
        # Another rider cannot accept (or even see) someone else's offer.
        stolen = await accept_offer(api, r_mid, offer["offer_id"])
        assert stolen.status_code == 404 and stolen.json()["error"]["code"] == "OFFER_NOT_FOUND"


async def test_unanswered_offer_moves_to_next_rider_and_late_accept_is_rejected(api):
    actors = await create_actors(api, riders=2, restaurants=1, customers=1, spread_km=0.05)
    restaurant, (r_near, r_next) = actors["restaurants"][0], actors["riders"]
    pinger = Pinger(api)
    pinger.place(r_near, *north_of(restaurant, 0.3))
    pinger.place(r_next, *north_of(restaurant, 1.0))

    async with pinger:
        order = await place_ready_order(api, actors["customers"][0], restaurant)
        first_rider, first_offer = await wait_for_offer(api, [r_near, r_next], order["id"])
        assert first_rider["id"] == r_near["id"]

        # r_near stays silent past the window -> the order moves on to r_next.
        second_rider, second_offer = await wait_for_offer(api, [r_next], order["id"], timeout=10)
        assert second_offer["offer_id"] != first_offer["offer_id"]

        late = await accept_offer(api, r_near, first_offer["offer_id"])
        assert late.status_code == 409 and late.json()["error"]["code"] == "OFFER_EXPIRED"

        won = await accept_offer(api, r_next, second_offer["offer_id"])
        assert won.status_code == 200, won.text
        assert won.json()["order"]["rider_id"] == r_next["id"]

        assert (await get_order(api, order["id"], actors["customers"][0]))["rider_id"] == r_next["id"]
        assert (await rider_status(api, r_near))["slots_used"] == 0
        await invariants_ok(api)


async def test_reject_moves_order_to_next_rider(api):
    actors = await create_actors(api, riders=2, restaurants=1, customers=1, spread_km=0.05)
    restaurant, (r_near, r_next) = actors["restaurants"][0], actors["riders"]
    pinger = Pinger(api)
    pinger.place(r_near, *north_of(restaurant, 0.2))
    pinger.place(r_next, *north_of(restaurant, 0.9))

    async with pinger:
        order = await place_ready_order(api, actors["customers"][0], restaurant)
        _, offer = await wait_for_offer(api, [r_near], order["id"])
        resp = await api.post(f"/api/riders/{r_near['id']}/offers/{offer['offer_id']}/reject", headers=auth(r_near))
        assert resp.status_code == 200 and resp.json()["status"] == "REJECTED"

        again = await api.post(f"/api/riders/{r_near['id']}/offers/{offer['offer_id']}/reject", headers=auth(r_near))
        assert again.status_code == 409 and again.json()["error"]["code"] == "OFFER_NOT_PENDING"
        accept_rejected = await accept_offer(api, r_near, offer["offer_id"])
        assert accept_rejected.status_code == 409

        rider, _ = await wait_for_offer(api, [r_next], order["id"], timeout=5)
        assert rider["id"] == r_next["id"]
        assert (await rider_status(api, r_near))["slots_used"] == 0


async def test_accept_assigns_rider_and_full_flow_frees_the_slot(api):
    actors = await create_actors(api, riders=2, restaurants=1, customers=1, spread_km=0.05)
    restaurant, customer = actors["restaurants"][0], actors["customers"][0]
    rider, outsider = actors["riders"]
    pinger = Pinger(api)
    pinger.place(rider, *north_of(restaurant, 0.2))
    pinger.place(outsider, *north_of(restaurant, 4.0))

    async with pinger:
        order = await place_ready_order(api, customer, restaurant)
        _, offer = await wait_for_offer(api, [rider], order["id"])
        resp = await accept_offer(api, rider, offer["offer_id"])
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "ACCEPTED" and body["order_id"] == order["id"]
        assert body["order"]["rider_id"] == rider["id"] and body["order"]["status"] == "READY"

        seen = await get_order(api, order["id"], customer)
        assert seen["rider_id"] == rider["id"] and seen["dispatch"]["state"] == "ASSIGNED"
        status = await rider_status(api, rider)
        assert status["slots_used"] == 1 and [a["id"] for a in status["active_orders"]] == [order["id"]]

        # Only the assigned rider may pick up.
        wrong = await set_status(api, order["id"], outsider, "PICKED_UP")
        assert wrong.status_code == 403, wrong.text

        picked = await set_status(api, order["id"], rider, "PICKED_UP")
        assert picked.status_code == 200, picked.text
        # Pings now fan out to the customer's order (rider has 1 active order).
        moved = await ping(api, rider, *north_of(restaurant, 0.5))
        assert moved.json()["active_orders"] == [order["id"]]
        delivered = await set_status(api, order["id"], rider, "DELIVERED")
        assert delivered.status_code == 200 and delivered.json()["status"] == "DELIVERED"

        status = await rider_status(api, rider)
        assert status["slots_used"] == 0 and status["active_orders"] == []
        assert (await ping(api, rider, *north_of(restaurant, 0.5))).json()["active_orders"] == []
        await invariants_ok(api)


async def test_rider_never_exceeds_capacity_and_gets_next_order_after_delivery(api):
    actors = await create_actors(api, riders=1, restaurants=1, customers=1, spread_km=0.05, capacity=1)
    restaurant, customer, rider = actors["restaurants"][0], actors["customers"][0], actors["riders"][0]
    pinger = Pinger(api)
    pinger.place(rider, *north_of(restaurant, 0.3))

    async with pinger:
        orders = [await place_ready_order(api, customer, restaurant) for _ in range(3)]
        order_ids = {o["id"] for o in orders}
        delivered: list[str] = []

        for _ in range(3):

            async def one_offer():
                offers = await get_offers(api, rider)
                assert len(offers) <= 1, offers  # capacity 1 => never more than one outstanding offer
                return offers[0] if offers else None

            offer = await wait_until(one_offer, timeout=10, interval=0.2)
            assert offer["order_id"] in order_ids and offer["order_id"] not in delivered
            assert (await accept_offer(api, rider, offer["offer_id"])).status_code == 200

            # While full, no further offers arrive and the load stays at capacity.
            for _ in range(5):
                await asyncio.sleep(0.3)
                assert await get_offers(api, rider) == []
                assert (await rider_status(api, rider))["slots_used"] == 1

            assert (await set_status(api, offer["order_id"], rider, "PICKED_UP")).status_code == 200
            assert (await set_status(api, offer["order_id"], rider, "DELIVERED")).status_code == 200
            delivered.append(offer["order_id"])

        assert set(delivered) == order_ids
        assert (await rider_status(api, rider))["slots_used"] == 0
        await invariants_ok(api)


async def test_offer_endpoints_reject_bad_ids_and_wrong_roles(api):
    actors = await create_actors(api, riders=1, customers=1)
    rider, customer = actors["riders"][0], actors["customers"][0]

    missing = await accept_offer(api, rider, str(uuid.uuid4()))
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "OFFER_NOT_FOUND"
    garbage = await accept_offer(api, rider, "not-a-uuid")
    assert garbage.status_code == 404

    as_customer = await api.get(f"/api/riders/{rider['id']}/offers", headers=auth(customer))
    assert as_customer.status_code == 403
    no_token = await api.get(f"/api/riders/{rider['id']}/offers")
    assert no_token.status_code == 401
    assert (await api.get(f"/api/riders/{rider['id']}/offers", headers=auth(rider))).json() == {"offers": []}


async def test_free_riders_beyond_the_50_nearest_still_get_orders(api):
    """60 capacity-1 riders around one restaurant hold their orders: the 51st-60th orders must reach the
    riders further out (progressive GEOSEARCH 50 -> 500 -> all), not wait forever behind 50 full riders."""
    actors = await create_actors(api, riders=60, restaurants=1, customers=5, capacity=1, spread_km=1.5)
    restaurant, riders = actors["restaurants"][0], actors["riders"]
    pinger = Pinger(api, {r["id"]: (r, r["lat"], r["lng"]) for r in riders})
    holding: dict[str, str] = {}

    async with pinger:
        sem = asyncio.Semaphore(16)

        async def make(i: int) -> dict[str, Any]:
            async with sem:
                return await place_ready_order(api, actors["customers"][i % 5], restaurant)

        orders = await asyncio.gather(*(make(i) for i in range(60)))
        order_ids = {o["id"] for o in orders}
        deadline = asyncio.get_running_loop().time() + 40

        async def rider_loop(rider: dict[str, Any]) -> None:
            while rider["id"] not in holding and asyncio.get_running_loop().time() < deadline:
                for offer in await get_offers(api, rider):
                    if (await accept_offer(api, rider, offer["offer_id"])).status_code == 200:
                        holding[rider["id"]] = offer["order_id"]  # hold it: capacity 1 => this rider is now full
                        break
                await asyncio.sleep(0.3)

        await asyncio.gather(*(rider_loop(r) for r in riders))

    assert set(holding.values()) == order_ids, f"{len(order_ids - set(holding.values()))} orders never assigned"
    assert len(holding) == 60
    await invariants_ok(api)


async def test_worker_rebuilds_tracking_state_after_redis_wipe(api):
    actors = await create_actors(api, riders=1, restaurants=1, customers=1, spread_km=0.05)
    rider, restaurant = actors["riders"][0], actors["restaurants"][0]
    async with Pinger(api, {rider["id"]: (rider, *north_of(restaurant, 0.2))}):
        order = await place_ready_order(api, actors["customers"][0], restaurant)
        _, offer = await wait_for_offer(api, [rider], order["id"])
        assert (await accept_offer(api, rider, offer["offer_id"])).status_code == 200
        assert (await ping(api, rider, *north_of(restaurant, 0.2))).json()["active_orders"] == [order["id"]]

        # Simulate losing the derived Redis state (flush/restart).
        r = aioredis.from_url(TEST_REDIS, decode_responses=True)
        await r.delete(Keys.rider_orders(rider["id"]), Keys.order_track(order["id"]))
        assert (await ping(api, rider, *north_of(restaurant, 0.2))).json()["active_orders"] == []

        # Run the worker's 30 s self-healing step directly against the same Postgres/Redis.
        await app_db.connect(TEST_DB, 1, 2)
        await app_redis.connect(TEST_REDIS)
        try:
            recreated = await DispatchWorker().rebuild_tracking_state()
        finally:
            await app_redis.close()
            await app_db.close()
        assert recreated >= 1
        assert await r.hget(Keys.order_track(order["id"]), "rider_id") == rider["id"]
        assert (await ping(api, rider, *north_of(restaurant, 0.2))).json()["active_orders"] == [order["id"]]
        await r.aclose()
