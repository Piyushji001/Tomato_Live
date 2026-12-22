"""The brief's contract, exercised with exactly the paths, bodies and headers it specifies (no helpers that could hide a drift)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid

import pytest

from app.eval.demo_accounts import DEMO_ACCOUNTS, DEMO_PASSWORD
from tests.helpers import unique_point, wait_until

pytestmark = pytest.mark.integration


async def test_contract_exactly_as_written_in_the_brief(api):
    near = unique_point()
    actors = (
        await api.post("/api/eval/actors", json={"riders": 1, "restaurants": 1, "customers": 1, "near": near, "rider_capacity": 2})
    ).json()
    assert {"id", "token", "capacity"} <= set(actors["riders"][0])
    assert {"id", "token"} <= set(actors["restaurants"][0]) and {"id", "token"} <= set(actors["customers"][0])
    rider, restaurant, customer = actors["riders"][0], actors["restaurants"][0], actors["customers"][0]
    bearer = {k: {"Authorization": f"Bearer {a['token']}"} for k, a in {"r": rider, "k": restaurant, "c": customer}.items()}

    created = await api.post(
        "/api/orders",
        json={"restaurant_id": restaurant["id"], "items": [{"name": "Pizza", "quantity": 1, "price": 250}]},
        headers={**bearer["c"], "Idempotency-Key": uuid.uuid4().hex},
    )
    order = created.json()
    assert {"id", "status", "total"} <= set(order) and order["status"] == "PLACED"

    raw = json.dumps(
        {"id": "evt_" + uuid.uuid4().hex, "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": order["total"]}}
    )
    t = int(time.time())
    v1 = hmac.new(b"whsec_aiopen_r2_test", f"{t}.{raw}".encode(), hashlib.sha256).hexdigest()
    paid = await api.post(
        "/api/payments/webhook", content=raw, headers={"X-Signature": f"t={t},v1={v1}", "Content-Type": "application/json"}
    )
    assert paid.status_code == 200, paid.text

    status_url = f"/api/orders/{order['id']}/status"
    for status in ("ACCEPTED", "READY"):
        assert (await api.post(status_url, json={"status": status}, headers=bearer["k"])).status_code == 200
    assert (await api.post(f"/api/riders/{rider['id']}/location", json=near, headers=bearer["r"])).status_code == 200

    async def offered():
        offers = (await api.get(f"/api/riders/{rider['id']}/offers", headers=bearer["r"])).json()["offers"]
        return next((o for o in offers if o["order_id"] == order["id"]), None)

    offer = await wait_until(offered)
    accepted = await api.post(f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept", headers=bearer["r"])
    assert accepted.status_code == 200, accepted.text

    async with api.stream("GET", f"/api/orders/{order['id']}/track", headers=bearer["c"]) as stream:
        assert stream.status_code == 200 and stream.headers["content-type"].startswith("text/event-stream")
        async for line in stream.aiter_lines():
            if line.startswith("data:"):
                event = json.loads(line[5:])
                assert event["location"] and event["eta"]["seconds"] > 0
                break

    answer = await api.post("/api/support/ask", json={"order_id": order["id"], "question": "where is my order?"}, headers=bearer["c"])
    assert answer.status_code == 200 and answer.json()["tool_calls"]
    for status in ("PICKED_UP", "DELIVERED"):
        assert (await api.post(status_url, json={"status": status}, headers=bearer["r"])).status_code == 200
    assert (await api.get(f"/api/orders/{order['id']}", headers=bearer["c"])).json()["status"] == "DELIVERED"
    assert (await api.get("/docs")).status_code == 200


async def test_demo_logins_from_the_readme_work(api):
    for role, email, *_ in DEMO_ACCOUNTS:
        resp = await api.post("/api/auth/login", json={"email": email, "password": DEMO_PASSWORD}, headers={"X-Forwarded-For": "10.77.0.1"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["user"]["role"] == role
