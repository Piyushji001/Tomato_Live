"""M5: customers subscribe to their order and get rider location + status in real time, with an updating ETA."""

from __future__ import annotations

import pytest

from app.geo import move_towards
from tests.helpers import (
    accept_offer,
    auth,
    create_actors,
    create_order,
    pay,
    ping,
    set_status,
    wait_for_offer,
)
from tests.integration.sse import open_sse

pytestmark = pytest.mark.integration


async def test_sse_streams_status_location_and_falling_eta_until_delivered(api, server):
    actors = await create_actors(api, riders=1, restaurants=1, customers=1, spread_km=1.0)
    rider, restaurant, customer = actors["riders"][0], actors["restaurants"][0], actors["customers"][0]
    resp = await create_order(api, customer, restaurant)
    assert resp.status_code == 201, resp.text
    order = resp.json()
    oid = order["id"]

    stream = await open_sse(server, f"/api/orders/{oid}/track", params={"token": customer["token"]})
    try:
        assert stream.status_code == 200
        assert stream.content_type.startswith("text/event-stream")
        snap = await stream.wait_for(lambda e: e["type"] == "snapshot")
        assert stream.events[0]["type"] == "snapshot"
        assert snap["data"]["status"] == "PLACED" and snap["data"]["eta"]["seconds"] > 0
        assert snap["data"]["location"] is None  # no rider yet
        assert stream.retry == 3000

        assert (await pay(api, order)).status_code == 200
        assert (await set_status(api, oid, restaurant, "ACCEPTED")).status_code == 200
        accepted = await stream.wait_for(lambda e: e["type"] == "status" and e["data"]["status"] == "ACCEPTED")
        assert accepted["data"]["eta"]["stage"] == "preparing"
        assert (await ping(api, rider, rider["lat"], rider["lng"])).status_code == 200  # keep the rider online
        assert (await set_status(api, oid, restaurant, "READY")).status_code == 200
        await stream.wait_for(lambda e: e["type"] == "status" and e["data"]["status"] == "READY")

        # Dispatch offers the order to our only rider; they accept.
        offering_rider, offer = await wait_for_offer(api, [rider], oid)
        assert (await accept_offer(api, offering_rider, offer["offer_id"])).status_code == 200
        assigned = await stream.wait_for(lambda e: e["type"] == "status" and e["data"].get("rider"))
        assert assigned["data"]["rider"]["id"] == rider["id"]

        # Rider rides toward the restaurant: each ping -> a location event with a smaller ETA.
        pickup, dropoff = order["pickup"], order["dropoff"]
        lat, lng, _ = move_towards(pickup["lat"], pickup["lng"], pickup["lat"] + 0.02, pickup["lng"], 2.0)  # ~2 km away
        etas = []
        for _ in range(3):
            before = len(stream.of_type("location"))
            assert (await ping(api, rider, lat, lng)).status_code == 200
            event = await stream.wait_for(lambda e, n=before: e["type"] == "location" and len(stream.of_type("location")) > n)
            event = stream.of_type("location")[-1]
            assert event["data"]["rider"]["lat"] == pytest.approx(lat, abs=1e-4)
            assert event["data"]["location"] == {"lat": event["data"]["rider"]["lat"], "lng": event["data"]["rider"]["lng"]}
            assert event["data"]["eta"]["stage"] == "rider_to_restaurant"
            etas.append(event["data"]["eta"]["seconds"])
            lat, lng, _ = move_towards(lat, lng, pickup["lat"], pickup["lng"], 0.6)
        assert etas[0] > etas[1] > etas[2], etas

        assert (await set_status(api, oid, rider, "PICKED_UP")).status_code == 200
        await stream.wait_for(lambda e: e["type"] == "status" and e["data"]["status"] == "PICKED_UP")

        # Rider rides toward the customer: ETA to the customer keeps falling.
        lat, lng = pickup["lat"], pickup["lng"]
        transit = []
        for _ in range(3):
            before = len(stream.of_type("location"))
            assert (await ping(api, rider, lat, lng)).status_code == 200
            await stream.wait_for(lambda e, n=before: len(stream.of_type("location")) > n)
            event = stream.of_type("location")[-1]
            assert event["data"]["status"] == "PICKED_UP" and event["data"]["eta"]["stage"] == "to_customer"
            transit.append(event["data"]["eta"]["seconds"])
            lat, lng, _ = move_towards(lat, lng, dropoff["lat"], dropoff["lng"], 0.4)
        assert transit[0] > transit[1] > transit[2], transit

        assert (await set_status(api, oid, rider, "DELIVERED")).status_code == 200
        final = await stream.wait_for(lambda e: e["type"] == "status" and e["data"]["status"] == "DELIVERED")
        assert final["data"]["eta"]["seconds"] == 0
        await stream.task  # the server ends the stream after the terminal event
        assert stream.closed_by_server
        ids = [int(e["id"]) for e in stream.events]
        assert ids == sorted(ids) and len(set(ids)) == len(ids)
        # Unnamed SSE messages: EventSource.onmessage / generic clients see every event.
        assert {e["event"] for e in stream.events} == {"message"}
    finally:
        await stream.close()


async def test_sse_accepts_bearer_header_and_restaurant(api, server):
    actors = await create_actors(api, restaurants=1, customers=1)
    restaurant, customer = actors["restaurants"][0], actors["customers"][0]
    order = (await create_order(api, customer, restaurant)).json()
    for actor in (customer, restaurant):
        stream = await open_sse(server, f"/api/orders/{order['id']}/track", headers=auth(actor))
        try:
            assert stream.status_code == 200
            snap = await stream.wait_for(lambda e: e["type"] == "snapshot")
            assert snap["data"]["order_id"] == order["id"] and snap["data"]["rider"] is None
        finally:
            await stream.close()


async def test_sse_rejects_other_customers_and_bad_tokens(api):
    actors = await create_actors(api, restaurants=1, customers=2)
    restaurant, owner, stranger = actors["restaurants"][0], actors["customers"][0], actors["customers"][1]
    order = (await create_order(api, owner, restaurant)).json()
    path = f"/api/orders/{order['id']}/track"

    resp = await api.get(path, params={"token": stranger["token"]})
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "NOT_YOUR_ORDER"
    resp = await api.get(path, params={"token": "not-a-jwt"})
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "INVALID_TOKEN"
    resp = await api.get(path)
    assert resp.status_code == 401
    resp = await api.get("/api/orders/not-a-uuid/track", params={"token": owner["token"]})
    assert resp.status_code == 404


async def test_sse_on_finished_order_sends_snapshot_and_closes(api, server):
    actors = await create_actors(api, restaurants=1, customers=1)
    restaurant, customer = actors["restaurants"][0], actors["customers"][0]
    order = (await create_order(api, customer, restaurant)).json()
    assert (await set_status(api, order["id"], customer, "CANCELLED", reason="changed my mind")).status_code == 200
    stream = await open_sse(server, f"/api/orders/{order['id']}/track", params={"token": customer["token"]})
    await stream.task
    assert stream.closed_by_server
    assert [e["type"] for e in stream.events] == ["snapshot"]
    assert stream.events[0]["data"]["status"] == "CANCELLED"


async def test_eta_polling_endpoint(api):
    actors = await create_actors(api, restaurants=1, customers=2)
    restaurant, customer, stranger = actors["restaurants"][0], actors["customers"][0], actors["customers"][1]
    order = (await create_order(api, customer, restaurant)).json()
    resp = await api.get(f"/api/orders/{order['id']}/eta", headers=auth(customer))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "PLACED" and body["eta"]["seconds"] > 0 and body["eta"]["stage"] == "awaiting_restaurant"
    assert body["location"] is None
    assert (await api.get(f"/api/orders/{order['id']}/eta", headers=auth(stranger))).status_code == 403
