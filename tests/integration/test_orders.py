"""Order API + state machine + idempotency, against a real server/Postgres/Redis."""

import asyncio
import uuid

import pytest

from tests.helpers import (
    DEFAULT_ITEMS,
    admin_token,
    auth,
    create_actors,
    create_order,
    get_order,
    pay,
    place_ready_order,
    set_status,
)

pytestmark = pytest.mark.integration


async def _new_order(api, actors, **kw):
    resp = await create_order(api, actors["customers"][0], actors["restaurants"][0], **kw)
    assert resp.status_code == 201, resp.text
    return resp.json()


# ----------------------------------------------------------------- creation


async def test_create_order_contract(api):
    a = await create_actors(api, restaurants=1, customers=1)
    resp = await create_order(api, a["customers"][0], a["restaurants"][0])
    assert resp.status_code == 201, resp.text
    order = resp.json()
    assert {"id", "status", "total"} <= set(order)
    assert order["status"] == "PLACED"
    assert order["payment_status"] == "PENDING"
    assert order["total"] == 447.0 == sum(i["quantity"] * i["price"] for i in DEFAULT_ITEMS)
    assert order["customer_id"] == a["customers"][0]["id"]
    assert order["restaurant_id"] == a["restaurants"][0]["id"]
    assert resp.headers["location"] == f"/api/orders/{order['id']}"
    assert "idempotent-replayed" not in resp.headers
    # drop-off defaulted to the customer's saved location
    assert order["dropoff"] == {"lat": pytest.approx(a["customers"][0]["lat"]), "lng": pytest.approx(a["customers"][0]["lng"])}


async def test_explicit_dropoff_and_menu_prices(api):
    a = await create_actors(api, restaurants=1, customers=1)
    order = await _new_order(
        api,
        a,
        items=[{"item_id": "m1"}, {"name": "cold coffee", "qty": 2}],
        extra={"delivery_location": {"lat": a["near"]["lat"], "lng": a["near"]["lng"]}},
    )
    assert order["total"] == 447.0
    assert order["items"][0]["name"] == "Margherita Pizza"
    assert order["dropoff"]["lat"] == pytest.approx(a["near"]["lat"])


async def test_item_without_price_not_on_menu(api):
    a = await create_actors(api, restaurants=1, customers=1)
    resp = await create_order(api, a["customers"][0], a["restaurants"][0], items=[{"name": "Mystery dish"}])
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "ITEM_PRICE_REQUIRED"


async def test_unpriced_items_with_client_total(api):
    a = await create_actors(api, restaurants=1, customers=1)
    resp = await create_order(api, a["customers"][0], a["restaurants"][0], items=[{"name": "Burger", "quantity": 1}], extra={"total": 250})
    assert resp.status_code == 201, resp.text
    order = resp.json()
    assert order["total"] == 250.0 and order["subtotal"] == 250.0
    assert order["items"][0]["unit_price"] is None and order["items"][0]["line_total"] is None
    paid = await pay(api, order)
    assert paid.status_code == 200 and paid.json()["outcome"] == "applied"


async def test_client_total_never_overrides_priced_items(api):
    a = await create_actors(api, restaurants=1, customers=1)
    resp = await create_order(api, a["customers"][0], a["restaurants"][0], extra={"total": 1})
    assert resp.status_code == 201, resp.text
    assert resp.json()["total"] == 447.0


async def test_unknown_restaurant(api):
    a = await create_actors(api, customers=1)
    for rid in (str(uuid.uuid4()), "not-a-uuid", a["customers"][0]["id"]):
        resp = await create_order(api, a["customers"][0], {"id": rid})
        assert resp.status_code == 404, resp.text
        assert resp.json()["error"]["code"] == "RESTAURANT_NOT_FOUND"


async def test_idempotent_replay_returns_same_order(api):
    a = await create_actors(api, restaurants=1, customers=1)
    key = f"key-{uuid.uuid4()}"
    first = await create_order(api, a["customers"][0], a["restaurants"][0], key=key)
    second = await create_order(api, a["customers"][0], a["restaurants"][0], key=key)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert second.headers.get("idempotent-replayed") == "true"
    listing = await api.get("/api/orders", headers=auth(a["customers"][0]))
    assert [o["id"] for o in listing.json()["orders"]] == [first.json()["id"]]


async def test_concurrent_same_key_creates_exactly_one_order(api):
    a = await create_actors(api, restaurants=1, customers=1)
    key = f"race-{uuid.uuid4()}"
    responses = await asyncio.gather(*[create_order(api, a["customers"][0], a["restaurants"][0], key=key) for _ in range(10)])
    assert all(r.status_code == 201 for r in responses), [r.text for r in responses]
    assert len({r.json()["id"] for r in responses}) == 1
    listing = await api.get("/api/orders", headers=auth(a["customers"][0]))
    assert len(listing.json()["orders"]) == 1


async def test_same_key_is_scoped_per_customer(api):
    a = await create_actors(api, restaurants=1, customers=2)
    key = f"shared-{uuid.uuid4()}"
    one = await create_order(api, a["customers"][0], a["restaurants"][0], key=key)
    two = await create_order(api, a["customers"][1], a["restaurants"][0], key=key)
    assert one.status_code == two.status_code == 201
    assert one.json()["id"] != two.json()["id"]


async def test_same_key_different_body_rejected(api):
    a = await create_actors(api, restaurants=1, customers=1)
    key = f"key-{uuid.uuid4()}"
    first = await create_order(api, a["customers"][0], a["restaurants"][0], key=key)
    assert first.status_code == 201
    second = await create_order(api, a["customers"][0], a["restaurants"][0], key=key, items=[{"name": "Tea", "price": 10}])
    assert second.status_code == 422
    assert second.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


async def test_missing_idempotency_key(api):
    a = await create_actors(api, restaurants=1, customers=1)
    resp = await api.post(
        "/api/orders", json={"restaurant_id": a["restaurants"][0]["id"], "items": DEFAULT_ITEMS}, headers=auth(a["customers"][0])
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"


async def test_only_customers_create_orders(api):
    a = await create_actors(api, riders=1, restaurants=1, customers=1)
    for actor in (a["riders"][0], a["restaurants"][0]):
        resp = await create_order(api, actor, a["restaurants"][0])
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "FORBIDDEN_ROLE"
    resp = await api.post(
        "/api/orders", json={"restaurant_id": a["restaurants"][0]["id"], "items": DEFAULT_ITEMS}, headers={"Idempotency-Key": "x"}
    )
    assert resp.status_code == 401


async def test_validation_error_format(api):
    a = await create_actors(api, restaurants=1, customers=1)
    resp = await create_order(api, a["customers"][0], a["restaurants"][0], items=[{"name": "x", "quantity": 0, "price": 1}])
    assert resp.status_code == 422
    err = resp.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert isinstance(err["details"], list) and err["details"][0]["field"].startswith("body")
    assert err["request_id"]


# ----------------------------------------------------------------- reads


async def test_get_order_details_and_access(api):
    a = await create_actors(api, riders=1, restaurants=2, customers=2)
    order = await _new_order(api, a)
    data = await get_order(api, order["id"], a["customers"][0])
    assert data["id"] == order["id"] and data["status"] == "PLACED"
    assert "rider" in data and data["rider"] is None
    assert data["eta"]["stage"] == "awaiting_restaurant" and data["eta"]["seconds"] > 0
    assert [e["type"] for e in data["timeline"]] == ["CREATED"]
    assert (await get_order(api, order["id"], a["restaurants"][0]))["id"] == order["id"]
    assert (await get_order(api, order["id"], await admin_token(api)))["id"] == order["id"]

    for outsider in (a["customers"][1], a["restaurants"][1], a["riders"][0]):
        resp = await api.get(f"/api/orders/{order['id']}", headers=auth(outsider))
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "NOT_YOUR_ORDER"


async def test_get_unknown_or_invalid_order(api):
    a = await create_actors(api, customers=1)
    for oid in (str(uuid.uuid4()), "nope", "123"):
        resp = await api.get(f"/api/orders/{oid}", headers=auth(a["customers"][0]))
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "ORDER_NOT_FOUND"
        resp = await set_status(api, oid, a["customers"][0], "CANCELLED")
        assert resp.status_code == 404


async def test_list_orders_scoped(api):
    a = await create_actors(api, restaurants=1, customers=2)
    mine = await _new_order(api, a)
    resp = await api.get("/api/orders", headers=auth(a["customers"][1]))
    assert resp.status_code == 200 and resp.json()["orders"] == []
    resp = await api.get("/api/orders?status=placed", headers=auth(a["restaurants"][0]))
    assert [o["id"] for o in resp.json()["orders"]] == [mine["id"]]
    resp = await api.get("/api/orders?status=SHIPPED", headers=auth(a["restaurants"][0]))
    assert resp.status_code == 422


# ----------------------------------------------------------------- state machine


async def test_accept_requires_payment(api):
    a = await create_actors(api, restaurants=1, customers=1)
    order = await _new_order(api, a)
    resp = await set_status(api, order["id"], a["restaurants"][0], "ACCEPTED")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "PAYMENT_REQUIRED"
    assert (await pay(api, order)).status_code == 200
    resp = await set_status(api, order["id"], a["restaurants"][0], "accepted")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ACCEPTED" and body["payment_status"] == "PAID"
    assert body["timestamps"]["accepted_at"] and body["version"] > order["version"]


async def test_happy_path_to_ready(api):
    a = await create_actors(api, restaurants=1, customers=1)
    ready = await place_ready_order(api, a["customers"][0], a["restaurants"][0])
    assert ready["status"] == "READY"
    assert ready["dispatch"]["state"] in ("SEARCHING", "ASSIGNED")
    timeline = (await get_order(api, ready["id"], a["customers"][0]))["timeline"]
    assert [e["type"] for e in timeline][:4] == ["CREATED", "PAYMENT_SUCCEEDED", "STATUS_CHANGED", "STATUS_CHANGED"]


@pytest.mark.parametrize("target", ["READY", "PICKED_UP", "DELIVERED", "PLACED"])
async def test_illegal_jumps_from_placed(api, target):
    a = await create_actors(api, restaurants=1, customers=1)
    order = await _new_order(api, a)
    await pay(api, order)
    resp = await set_status(api, order["id"], await admin_token(api), target)
    assert resp.status_code == 409
    err = resp.json()["error"]
    assert err["code"] == "INVALID_TRANSITION"
    assert err["details"]["from"] == "PLACED" and set(err["details"]["allowed_next"]) == {"ACCEPTED", "CANCELLED"}
    assert (await get_order(api, order["id"], a["customers"][0]))["status"] == "PLACED"


async def test_same_status_and_backwards_rejected(api):
    a = await create_actors(api, restaurants=1, customers=1)
    order = await _new_order(api, a)
    await pay(api, order)
    restaurant = a["restaurants"][0]
    assert (await set_status(api, order["id"], restaurant, "ACCEPTED")).status_code == 200
    for target in ("ACCEPTED", "PLACED", "DELIVERED"):
        resp = await set_status(api, order["id"], restaurant, target)
        assert resp.status_code == 409, target
        assert resp.json()["error"]["code"] == "INVALID_TRANSITION"


async def test_unknown_status_value(api):
    a = await create_actors(api, restaurants=1, customers=1)
    order = await _new_order(api, a)
    resp = await set_status(api, order["id"], a["restaurants"][0], "SHIPPED")
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    resp = await api.post(f"/api/orders/{order['id']}/status", json={}, headers=auth(a["restaurants"][0]))
    assert resp.status_code == 422


async def test_role_and_ownership_rules(api):
    a = await create_actors(api, restaurants=2, customers=1)
    order = await _new_order(api, a)
    await pay(api, order)
    resp = await set_status(api, order["id"], a["customers"][0], "ACCEPTED")
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "TRANSITION_NOT_ALLOWED"
    resp = await set_status(api, order["id"], a["restaurants"][1], "ACCEPTED")
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "NOT_YOUR_ORDER"


async def test_customer_cancel_rules(api):
    a = await create_actors(api, restaurants=1, customers=1)
    placed = await _new_order(api, a)
    resp = await set_status(api, placed["id"], a["customers"][0], "CANCELLED", reason="changed my mind")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "CANCELLED" and body["cancel_reason"] == "changed my mind" and body["cancelled_by"] == "customer"
    # terminal: nothing moves a cancelled order
    for target in ("ACCEPTED", "CANCELLED", "READY"):
        resp = await set_status(api, placed["id"], await admin_token(api), target)
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "INVALID_TRANSITION"

    accepted = await _new_order(api, a)
    await pay(api, accepted)
    assert (await set_status(api, accepted["id"], a["restaurants"][0], "ACCEPTED")).status_code == 200
    resp = await set_status(api, accepted["id"], a["customers"][0], "CANCELLED")
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "TRANSITION_NOT_ALLOWED"
    resp = await set_status(api, accepted["id"], a["restaurants"][0], "CANCELLED", reason="out of stock")
    assert resp.status_code == 200
    assert resp.json()["payment_status"] == "REFUND_REQUIRED"


async def test_ready_cancel_admin_only_and_refund(api):
    a = await create_actors(api, restaurants=1, customers=1)
    ready = await place_ready_order(api, a["customers"][0], a["restaurants"][0])
    resp = await set_status(api, ready["id"], a["restaurants"][0], "CANCELLED")
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "TRANSITION_NOT_ALLOWED"
    resp = await set_status(api, ready["id"], await admin_token(api), "CANCELLED", reason="kitchen fire")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "CANCELLED" and body["payment_status"] == "REFUND_REQUIRED" and body["cancelled_by"] == "admin"


async def test_pickup_requires_assigned_rider(api):
    a = await create_actors(api, restaurants=1, customers=1)  # no riders -> nobody can be assigned
    ready = await place_ready_order(api, a["customers"][0], a["restaurants"][0])
    resp = await set_status(api, ready["id"], a["restaurants"][0], "PICKED_UP")
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "RIDER_NOT_ASSIGNED"
    resp = await set_status(api, ready["id"], await admin_token(api), "PICKED_UP")
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "RIDER_NOT_ASSIGNED"


async def test_concurrent_transitions_one_winner(api):
    a = await create_actors(api, restaurants=1, customers=1)
    order = await _new_order(api, a)
    await pay(api, order)
    results = await asyncio.gather(*[set_status(api, order["id"], a["restaurants"][0], "ACCEPTED") for _ in range(8)])
    codes = sorted(r.status_code for r in results)
    assert codes.count(200) == 1 and codes.count(409) == 7, codes
    timeline = (await get_order(api, order["id"], a["customers"][0]))["timeline"]
    assert sum(1 for e in timeline if e["to_status"] == "ACCEPTED") == 1


async def test_get_order_includes_delay_classification(api):
    actors = await create_actors(api, restaurants=1, customers=1)
    customer, restaurant = actors["customers"][0], actors["restaurants"][0]
    created = await create_order(api, customer, restaurant)
    assert created.status_code == 201, created.text
    order = await get_order(api, created.json()["id"], customer)
    assert order["delay"]["code"] in {"ON_TRACK", "AWAITING_PAYMENT"}
    assert order["delay"]["is_late"] is False
    assert isinstance(order["delay"]["evidence"], list)
