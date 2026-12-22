"""Ops endpoints: admin only; delay classification for ops; invariants; surge; online riders; stats."""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import TEST_DB
from tests.helpers import admin_token, auth, create_actors, create_order, pay, set_status

pytestmark = pytest.mark.integration

OPS_PATHS = ["/api/ops/delays", "/api/ops/invariants", "/api/ops/stats", "/api/ops/riders/online", "/api/ops/surge?lat=12.97&lng=77.59"]


async def test_ops_endpoints_are_admin_only(api):
    actors = await create_actors(api, riders=1, restaurants=1, customers=1)
    for path in OPS_PATHS:
        assert (await api.get(path)).status_code == 401, path
        for actor in (actors["customers"][0], actors["restaurants"][0], actors["riders"][0]):
            resp = await api.get(path, headers=auth(actor))
            assert resp.status_code == 403, path
            assert resp.json()["error"]["code"] == "FORBIDDEN_ROLE"


async def test_delays_classifies_late_orders_for_ops(api):
    admin = await admin_token(api)
    actors = await create_actors(api, restaurants=1, customers=1)
    restaurant, customer = actors["restaurants"][0], actors["customers"][0]
    slow = (await create_order(api, customer, restaurant)).json()
    await pay(api, slow)  # paid but the restaurant never accepts
    unpaid = (await create_order(api, customer, restaurant)).json()
    conn = await asyncpg.connect(TEST_DB)
    try:
        await conn.execute(
            "UPDATE orders SET created_at = now() - interval '20 minutes', paid_at = now() - interval '19 minutes', "
            "promised_at = now() - interval '2 minutes' WHERE id = $1",
            slow["id"],
        )
        await conn.execute("UPDATE orders SET created_at = now() - interval '9 minutes' WHERE id = $1", unpaid["id"])
    finally:
        await conn.close()

    resp = await api.get("/api/ops/delays", params={"limit": 500}, headers=auth(admin))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    by_id = {o["order_id"]: o for o in body["orders"]}
    assert by_id[slow["id"]]["delay"]["code"] == "RESTAURANT_ACCEPTANCE_DELAY"
    assert by_id[slow["id"]]["delay"]["is_late"] is True
    assert by_id[unpaid["id"]]["delay"]["code"] == "AWAITING_PAYMENT"
    assert body["summary"]["RESTAURANT_ACCEPTANCE_DELAY"] >= 1 and body["summary"]["AWAITING_PAYMENT"] >= 1

    one = await api.get(f"/api/ops/orders/{slow['id']}/delay", headers=auth(admin))
    assert one.status_code == 200
    assert one.json()["delay"]["code"] == "RESTAURANT_ACCEPTANCE_DELAY"
    assert any(s["stage"] == "restaurant_accept" for s in one.json()["delay"]["stages"])
    assert (await api.get("/api/ops/orders/not-a-uuid/delay", headers=auth(admin))).status_code == 404


async def test_invariants_surge_riders_and_stats(api):
    admin = await admin_token(api)
    actors = await create_actors(api, riders=3, restaurants=1, customers=1, spread_km=1.0)
    near = actors["near"]
    order = (await create_order(api, actors["customers"][0], actors["restaurants"][0])).json()
    await pay(api, order)
    await set_status(api, order["id"], actors["restaurants"][0], "ACCEPTED")

    inv = await api.get("/api/ops/invariants", headers=auth(admin))
    assert inv.status_code == 200 and inv.json()["ok"] is True

    surge = await api.get("/api/ops/surge", params={"lat": near["lat"], "lng": near["lng"]}, headers=auth(admin))
    assert surge.status_code == 200, surge.text
    assert {"waiting_orders", "available_riders", "factor", "level"} <= set(surge.json())
    assert surge.json()["available_riders"] >= 3
    assert (await api.get("/api/ops/surge", params={"lat": 999, "lng": 0}, headers=auth(admin))).status_code == 422

    online = await api.get("/api/ops/riders/online", headers=auth(admin))
    assert online.status_code == 200
    ids = {r["id"] for r in online.json()["riders"]}
    assert {r["id"] for r in actors["riders"]} <= ids
    assert online.json()["count"] >= 3

    stats = await api.get("/api/ops/stats", headers=auth(admin))
    assert stats.status_code == 200
    assert stats.json()["orders_by_status"].get("ACCEPTED", 0) >= 1
    assert "ready_to_assigned" in stats.json()["avg_seconds"]
