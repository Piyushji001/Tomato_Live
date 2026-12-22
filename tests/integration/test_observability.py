"""Production extras: Prometheus metrics, rate-limit headers on every response, and the dispatch explainer."""

from __future__ import annotations

import re

import pytest

from tests.helpers import (
    accept_offer,
    admin_token,
    auth,
    create_actors,
    get_offers,
    ping,
    place_ready_order,
    wait_for_offer,
    wait_until,
)

pytestmark = pytest.mark.integration


def _metric(text: str, name: str, labels: str = "") -> float:
    """Value of one sample from the Prometheus text format (0 if absent)."""
    pattern = rf"^{re.escape(name)}{re.escape(labels)} ([0-9.e+-]+)$"
    match = re.search(pattern, text, re.MULTILINE)
    return float(match.group(1)) if match else 0.0


async def test_metrics_endpoint_counts_real_events(api):
    before = (await api.get("/metrics")).text
    actors = await create_actors(api, riders=1, restaurants=1, customers=1)
    order = await place_ready_order(api, actors["customers"][0], actors["restaurants"][0])
    rider = actors["riders"][0]
    assert (await ping(api, rider, actors["near"]["lat"], actors["near"]["lng"])).status_code == 200
    _, offer = await wait_for_offer(api, [rider], order["id"])
    assert (await accept_offer(api, rider, offer["offer_id"])).status_code == 200

    resp = await api.get("/metrics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    after = resp.text
    assert _metric(after, "tomato_orders_created_total") >= _metric(before, "tomato_orders_created_total") + 1
    assert _metric(after, "tomato_order_transitions_total", '{to_status="READY"}') >= 1
    assert _metric(after, "tomato_offer_outcomes_total", '{outcome="accepted"}') >= 1
    assert _metric(after, "tomato_rider_pings_total", '{result="accepted"}') >= 1
    assert _metric(after, "tomato_payment_webhooks_total", '{outcome="applied"}') >= 1
    assert _metric(after, "tomato_ready_to_assigned_seconds_count") >= 1
    assert _metric(after, "tomato_riders_online") >= 1
    assert 'tomato_http_requests_total{method="POST",route="/api/orders",status="201"}' in after


async def test_rate_limit_headers_on_successful_responses(api):
    actors = await create_actors(api, customers=1)
    resp = await api.get("/api/orders", headers=auth(actors["customers"][0]))
    assert resp.status_code == 200
    limit = int(resp.headers["X-RateLimit-Limit"])
    remaining = int(resp.headers["X-RateLimit-Remaining"])
    assert 0 <= remaining < limit
    assert 1 <= int(resp.headers["X-RateLimit-Reset"]) <= 60


async def test_dispatch_explainer_shows_timeout_handover(api):
    """Offer 1 expires (3s in tests), offer 2 goes to the next rider who accepts: both visible, in order."""
    actors = await create_actors(api, riders=2, restaurants=1, customers=1, spread_km=0.3)
    first_rider, second_rider = actors["riders"]
    order = await place_ready_order(api, actors["customers"][0], actors["restaurants"][0])

    ignored_rider, first_offer = await wait_for_offer(api, [first_rider, second_rider], order["id"])
    next_rider = second_rider if ignored_rider["id"] == first_rider["id"] else first_rider

    async def offered_to_next():
        return next((o for o in await get_offers(api, next_rider) if o["order_id"] == order["id"]), None)

    second_offer = await wait_until(offered_to_next, timeout=12)
    assert (await accept_offer(api, next_rider, second_offer["offer_id"])).status_code == 200

    admin = await admin_token(api)
    resp = await api.get(f"/api/ops/orders/{order['id']}/dispatch", headers=auth(admin))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    statuses = [o["status"] for o in body["offers"]]
    assert statuses == ["EXPIRED", "ACCEPTED"], statuses
    assert [o["rider_id"] for o in body["offers"]] == [ignored_rider["id"], next_rider["id"]]
    assert body["offers"][0]["offer_id"] == first_offer["offer_id"]
    assert body["offers"][0]["candidates"], "the ranking at decision time is recorded"
    assert body["rider_id"] == next_rider["id"]
    assert body["seconds_ready_to_assigned"] >= body["offer_timeout_seconds"]

    feed = await api.get("/api/ops/dispatches?limit=10", headers=auth(admin))
    assert feed.status_code == 200
    assert {o["offer_id"] for o in body["offers"]} <= {o["offer_id"] for o in feed.json()["offers"]}

    customer_view = await api.get(f"/api/ops/orders/{order['id']}/dispatch", headers=auth(actors["customers"][0]))
    assert customer_view.status_code == 403


async def test_ops_config_is_admin_only(api):
    admin = await admin_token(api)
    resp = await api.get("/api/ops/config", headers=auth(admin))
    assert resp.status_code == 200
    body = resp.json()
    assert body["dispatch"]["offer_timeout_seconds"] == 3  # tests/conftest.py
    assert {"batching", "surge", "rate_limits_per_minute"} <= set(body)
    actors = await create_actors(api, customers=1)
    assert (await api.get("/api/ops/config", headers=auth(actors["customers"][0]))).status_code == 403
