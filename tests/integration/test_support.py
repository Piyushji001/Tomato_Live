"""M7: support answers come from real order data via tool calls - never an invented status."""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import TEST_DB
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

pytestmark = pytest.mark.integration

EXPECTED_TOOLS = {"get_order_status", "get_rider_location", "get_eta", "classify_delay"}


async def ask(api, actor, question, order_id=None):
    body = {"question": question}
    if order_id:
        body["order_id"] = order_id
    return await api.post("/api/support/ask", json=body, headers=auth(actor))


def assert_grounded(body, status):
    assert body["facts"]["status"] == status
    assert body["provider"] == "rules" and body["guardrail"] == "rules_only" and body["grounded"] is True
    assert {c["name"] for c in body["tool_calls"]} >= EXPECTED_TOOLS
    for other in {"DELIVERED", "CANCELLED"} - {status}:
        assert other.lower() not in body["answer"].lower()


async def test_answers_track_the_real_status_through_the_lifecycle(api):
    actors = await create_actors(api, riders=1, restaurants=1, customers=1, spread_km=1.0)
    rider, restaurant, customer = actors["riders"][0], actors["restaurants"][0], actors["customers"][0]
    order = (await create_order(api, customer, restaurant)).json()
    oid = order["id"]

    body = (await ask(api, customer, "Where is my order?", oid)).json()
    assert body["intent"] == "where_is_my_order" and body["order_id"] == oid
    assert_grounded(body, "PLACED")
    assert "payment" in body["answer"]

    await pay(api, order)
    await set_status(api, oid, restaurant, "ACCEPTED")
    body = (await ask(api, customer, "any status update?", oid)).json()
    assert body["intent"] == "order_status"
    assert_grounded(body, "ACCEPTED")
    assert "being prepared" in body["answer"]

    await ping(api, rider, rider["lat"], rider["lng"])  # keep the rider online (test offline window is 5 s)
    await set_status(api, oid, restaurant, "READY")
    offering_rider, offer = await wait_for_offer(api, [rider], oid)
    assert (await accept_offer(api, offering_rider, offer["offer_id"])).status_code == 200
    await set_status(api, oid, rider, "PICKED_UP")
    body = (await ask(api, customer, "where is my food", oid)).json()
    assert_grounded(body, "PICKED_UP")
    assert "picked up" in body["answer"] and "km away" in body["answer"]
    assert body["facts"]["rider"]["id"] == rider["id"]
    assert body["facts"]["eta"]["stage"] == "to_customer"

    await set_status(api, oid, rider, "DELIVERED")
    body = (await ask(api, customer, "where is it?", oid)).json()
    assert body["facts"]["status"] == "DELIVERED" and "delivered" in body["answer"]


async def test_why_is_it_late_explains_kitchen_delay_with_evidence(api):
    actors = await create_actors(api, restaurants=1, customers=1)
    restaurant, customer = actors["restaurants"][0], actors["customers"][0]
    order = (await create_order(api, customer, restaurant)).json()
    await pay(api, order)
    await set_status(api, order["id"], restaurant, "ACCEPTED")
    # Make the kitchen 30 minutes slow and the order 10 minutes late (time travel in the DB).
    conn = await asyncpg.connect(TEST_DB)
    try:
        await conn.execute(
            "UPDATE orders SET accepted_at = now() - interval '30 minutes', promised_at = now() - interval '10 minutes' WHERE id = $1",
            order["id"],
        )
    finally:
        await conn.close()

    body = (await ask(api, customer, "Why is my order so late?", order["id"])).json()
    assert body["intent"] == "why_is_it_late"
    assert_grounded(body, "ACCEPTED")
    assert body["delay"]["code"] == "KITCHEN_PREP_DELAY" and body["delay"]["is_late"] is True
    assert body["delay"]["minutes_late"] >= 9.5
    assert "past the promised time" in body["answer"] and "kitchen" in body["answer"].lower()


async def test_order_is_found_from_question_or_latest_order(api):
    actors = await create_actors(api, restaurants=1, customers=1)
    restaurant, customer = actors["restaurants"][0], actors["customers"][0]
    first = (await create_order(api, customer, restaurant)).json()
    latest = (await create_order(api, customer, restaurant)).json()

    body = (await ask(api, customer, "where is my order?")).json()
    assert body["order_id"] == latest["id"]
    body = (await ask(api, customer, f"what about order {first['id']}?")).json()
    assert body["order_id"] == first["id"]


async def test_support_accepts_alias_fields(api):
    actors = await create_actors(api, restaurants=1, customers=1)
    restaurant, customer = actors["restaurants"][0], actors["customers"][0]
    order = (await create_order(api, customer, restaurant)).json()
    for body in (
        {"message": "where is my order?", "orderId": order["id"]},
        {"query": "why is it late?", "order_id": order["id"]},
        {"q": "status?", "orderId": order["id"]},
        {"text": "where is it"},
    ):
        resp = await api.post("/api/support/ask", json=body, headers=auth(customer))
        assert resp.status_code == 200, (body, resp.text)
        assert resp.json()["order_id"] == order["id"] and resp.json()["facts"]["status"] == "PLACED"


async def test_support_access_rules(api):
    actors = await create_actors(api, riders=1, restaurants=1, customers=2)
    restaurant, owner, stranger = actors["restaurants"][0], actors["customers"][0], actors["customers"][1]
    order = (await create_order(api, owner, restaurant)).json()

    resp = await ask(api, stranger, "where is my order?", order["id"])
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "NOT_YOUR_ORDER"
    resp = await ask(api, restaurant, "where is my order?", order["id"])
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "FORBIDDEN_ROLE"
    resp = await ask(api, actors["riders"][0], "where?", order["id"])
    assert resp.status_code == 403
    resp = await ask(api, stranger, "where is my order?")  # stranger has no orders at all
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "ORDER_NOT_FOUND"
    resp = await ask(api, owner, "where?", "00000000-0000-4000-8000-000000000000")
    assert resp.status_code == 404
    resp = await api.post("/api/support/ask", json={"question": ""}, headers=auth(owner))
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "VALIDATION_ERROR"
    resp = await api.post("/api/support/ask", json={"question": "hi", "order_id": "nope"}, headers=auth(owner))
    assert resp.status_code == 422
    resp = await api.post("/api/support/ask", json={"question": "hi"})
    assert resp.status_code == 401
