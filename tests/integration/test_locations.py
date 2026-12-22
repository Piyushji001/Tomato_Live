"""M3: rider location ingestion, validation/authorization, offline detection, Postgres snapshot."""

from __future__ import annotations

import asyncio
import time
import uuid

import asyncpg
import pytest

from tests.conftest import TEST_DB
from tests.helpers import admin_token, auth, create_actors, get_offers, ping, place_ready_order, wait_for_offer, wait_until

pytestmark = pytest.mark.integration


async def rider_status(api, rider):
    resp = await api.get(f"/api/riders/{rider['id']}", headers=auth(rider))
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_ping_updates_position_and_stale_ping_is_ignored(api):
    actors = await create_actors(api, riders=1)
    rider, near = actors["riders"][0], actors["near"]
    lat, lng = near["lat"] + 0.002, near["lng"] + 0.002
    now_ms = int(time.time() * 1000)

    resp = await ping(api, rider, lat, lng, timestamp=now_ms, speed=5.0, heading=90)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["accepted"] is True and body["stale"] is False and body["online"] is True
    assert body["rider_id"] == rider["id"] and body["active_orders"] == []

    status = await rider_status(api, rider)
    assert status["online"] is True
    assert status["location"]["lat"] == pytest.approx(lat) and status["location"]["lng"] == pytest.approx(lng)
    assert status["location"]["speed_kmph"] == pytest.approx(18.0)

    # An older fix arriving late (out-of-order delivery) must not move the rider backwards.
    stale = await ping(api, rider, lat + 0.05, lng, timestamp=now_ms - 10_000)
    assert stale.status_code == 200
    assert stale.json()["accepted"] is False and stale.json()["stale"] is True
    status = await rider_status(api, rider)
    assert status["location"]["lat"] == pytest.approx(lat)

    # Lenient field names are accepted.
    alias = await api.post(
        f"/api/riders/{rider['id']}/location",
        json={"latitude": lat + 0.001, "longitude": lng, "ts": now_ms + 1},
        headers=auth(rider),
    )
    assert alias.status_code == 200 and alias.json()["accepted"] is True
    assert (await rider_status(api, rider))["location"]["lat"] == pytest.approx(lat + 0.001)


async def test_ping_authorization_and_validation(api):
    actors = await create_actors(api, riders=2, restaurants=1, customers=1)
    r1, r2 = actors["riders"]
    near = actors["near"]

    other = await ping(api, {"id": r2["id"], "token": r1["token"]}, near["lat"], near["lng"])
    assert other.status_code == 403 and other.json()["error"]["code"] == "NOT_YOUR_RESOURCE"

    for actor in (actors["customers"][0], actors["restaurants"][0]):
        resp = await ping(api, {"id": r1["id"], "token": actor["token"]}, near["lat"], near["lng"])
        assert resp.status_code == 403 and resp.json()["error"]["code"] == "FORBIDDEN_ROLE"

    anon = await api.post(f"/api/riders/{r1['id']}/location", json={"lat": near["lat"], "lng": near["lng"]})
    assert anon.status_code == 401

    bad_lat = await ping(api, r1, 91.0, near["lng"])
    assert bad_lat.status_code == 422 and bad_lat.json()["error"]["code"] == "VALIDATION_ERROR"
    missing = await api.post(f"/api/riders/{r1['id']}/location", json={"lat": 10.0}, headers=auth(r1))
    assert missing.status_code == 422

    admin = await admin_token(api)
    unknown = await ping(api, {"id": str(uuid.uuid4()), "token": admin}, near["lat"], near["lng"])
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "RIDER_NOT_FOUND"
    ok = await ping(api, {"id": r1["id"], "token": admin}, near["lat"], near["lng"])
    assert ok.status_code == 200


async def test_silent_rider_goes_offline_gets_no_offers_and_comes_back(api):
    actors = await create_actors(api, riders=1, restaurants=1, customers=1, spread_km=0.2)
    rider = actors["riders"][0]

    assert (await rider_status(api, rider))["online"] is True  # eval riders spawn online

    async def offline() -> bool:
        return not (await rider_status(api, rider))["online"]

    await wait_until(offline, timeout=12, interval=0.5)  # RIDER_OFFLINE_AFTER_SECONDS=5 in tests

    order = await place_ready_order(api, actors["customers"][0], actors["restaurants"][0])
    await asyncio.sleep(2.5)
    assert await get_offers(api, rider) == []  # offline riders are not in the GEO index

    # Back online with one ping -> the waiting order is offered by the reconciliation sweep.
    resp = await ping(api, rider, rider["lat"], rider["lng"])
    assert resp.status_code == 200
    found_rider, offer = await wait_for_offer(api, [rider], order["id"], timeout=10)
    assert found_rider["id"] == rider["id"] and offer["order_id"] == order["id"]


async def test_positions_are_snapshotted_to_postgres_in_batches(api):
    actors = await create_actors(api, riders=1)
    rider, near = actors["riders"][0], actors["near"]
    lat, lng = near["lat"] + 0.003, near["lng"] - 0.003
    assert (await ping(api, rider, lat, lng)).status_code == 200

    conn = await asyncpg.connect(TEST_DB)
    try:

        async def flushed():
            row = await conn.fetchrow("SELECT last_lat, last_lng FROM riders WHERE id = $1", rider["id"])
            return row and row["last_lat"] == pytest.approx(lat) and row["last_lng"] == pytest.approx(lng)

        await wait_until(flushed, timeout=15, interval=0.5)  # flushed every ~10 s, never per ping
    finally:
        await conn.close()


async def test_bad_optional_fields_are_ignored_not_rejected(api):
    """iOS sends heading -1 / accuracy -1 for 'unknown'; a junk optional field must never lose a good position."""
    actors = await create_actors(api, riders=1)
    rider, near = actors["riders"][0], actors["near"]
    lat, lng = near["lat"] + 0.004, near["lng"]

    resp = await api.post(
        f"/api/riders/{rider['id']}/location",
        json={"lat": lat, "lng": lng, "heading": -1, "speed": 150, "accuracy": -1, "timestamp": {"bad": 1}},
        headers=auth(rider),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["accepted"] is True
    loc = (await rider_status(api, rider))["location"]
    assert loc["lat"] == pytest.approx(lat)
    assert loc["heading"] is None and loc["speed_kmph"] is None

    junk = await api.post(
        f"/api/riders/{rider['id']}/location",
        json={"lat": lat, "lng": lng, "speed": "fast", "heading": "north", "ts": "not-a-time"},
        headers=auth(rider),
    )
    assert junk.status_code == 200 and junk.json()["accepted"] is True


@pytest.mark.parametrize(
    "body",
    [
        {"location": {"lat": "LAT", "lng": "LNG"}},
        {"coords": {"latitude": "LAT", "longitude": "LNG", "heading": -1, "speed": 4.2}},
        {"position": {"lat": "LAT", "lon": "LNG"}},
        {"lat": "LAT", "lon": "LNG"},
    ],
)
async def test_nested_and_alternative_ping_shapes(api, body):
    actors = await create_actors(api, riders=1)
    rider, near = actors["riders"][0], actors["near"]
    lat, lng = near["lat"] - 0.003, near["lng"] + 0.003

    def fill(value):
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        return {"LAT": lat, "LNG": lng}.get(value, value) if isinstance(value, str) else value

    resp = await api.post(f"/api/riders/{rider['id']}/location", json=fill(body), headers=auth(rider))
    assert resp.status_code == 200, resp.text
    loc = (await rider_status(api, rider))["location"]
    assert loc["lat"] == pytest.approx(lat) and loc["lng"] == pytest.approx(lng)


@pytest.mark.parametrize(
    "body",
    [{"lng": 77.5}, {"lat": 95, "lng": 77.5}, {"lat": "abc", "lng": 77.5}, {"location": {"lat": 12.9}}, {}],
)
async def test_missing_or_invalid_position_is_422(api, body):
    actors = await create_actors(api, riders=1)
    rider = actors["riders"][0]
    resp = await api.post(f"/api/riders/{rider['id']}/location", json=body, headers=auth(rider))
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "VALIDATION_ERROR"
