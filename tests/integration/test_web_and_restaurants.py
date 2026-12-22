"""Restaurant catalogue API + the web app being served from the same origin without shadowing the API."""

from __future__ import annotations

import uuid

import pytest

from tests.helpers import auth, create_actors, create_order, set_status

pytestmark = pytest.mark.integration


async def test_restaurants_nearest_first_with_menu(api):
    actors = await create_actors(api, restaurants=3, customers=1)
    customer = actors["customers"][0]
    near = actors["near"]

    unauthenticated = await api.get("/api/restaurants")
    assert unauthenticated.status_code == 401

    resp = await api.get(f"/api/restaurants?lat={near['lat']}&lng={near['lng']}&radius_km=5", headers=auth(customer))
    assert resp.status_code == 200, resp.text
    listed = resp.json()["restaurants"]
    ours = {r["id"] for r in actors["restaurants"]}
    assert ours <= {r["id"] for r in listed}
    distances = [r["distance_km"] for r in listed]
    assert distances == sorted(distances)
    assert all(r["menu"] and {"id", "name", "price"} <= set(r["menu"][0]) for r in listed if r["id"] in ours)

    one = await api.get(f"/api/restaurants/{actors['restaurants'][0]['id']}", headers=auth(customer))
    assert one.status_code == 200 and one.json()["menu"], one.text


async def test_restaurant_not_found_and_invalid_id(api):
    actors = await create_actors(api, customers=1)
    customer = actors["customers"][0]
    missing = await api.get(f"/api/restaurants/{uuid.uuid4()}", headers=auth(customer))
    invalid = await api.get("/api/restaurants/not-a-uuid", headers=auth(customer))
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "RESTAURANT_NOT_FOUND"
    assert invalid.status_code == 404 and invalid.json()["error"]["code"] == "RESTAURANT_NOT_FOUND"


async def test_web_app_never_shadows_api_or_docs(api):
    unknown_api = await api.get("/api/definitely-not-a-route")
    assert unknown_api.status_code == 404
    assert unknown_api.json()["error"]["code"] == "NOT_FOUND"

    assert (await api.get("/docs")).status_code == 200
    assert (await api.get("/openapi.json")).status_code == 200
    assert (await api.get("/health")).status_code == 200

    root = await api.get("/")
    assert root.status_code == 200  # the web app when built, otherwise a JSON service description


async def test_mock_checkout_refuses_cancelled_and_paid_orders(api):
    actors = await create_actors(api, restaurants=1, customers=1)
    customer, restaurant = actors["customers"][0], actors["restaurants"][0]
    cancelled = (await create_order(api, customer, restaurant)).json()
    assert (await set_status(api, cancelled["id"], customer, "CANCELLED")).status_code == 200
    resp = await api.post("/api/payments/mock/checkout", json={"order_id": cancelled["id"]}, headers=auth(customer))
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "ORDER_CANCELLED"

    order = (await create_order(api, customer, restaurant)).json()
    first = await api.post("/api/payments/mock/checkout", json={"order_id": order["id"]}, headers=auth(customer))
    assert first.status_code == 200, first.text
    again = await api.post("/api/payments/mock/checkout", json={"order_id": order["id"]}, headers=auth(customer))
    assert again.status_code == 409 and again.json()["error"]["code"] == "ALREADY_PAID"


async def test_wrong_method_on_api_route_is_still_405(api):
    resp = await api.get("/api/payments/webhook")
    assert resp.status_code == 405
    assert resp.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


async def test_registered_restaurant_publishes_menu_and_gets_an_order(api):
    """The whole flow with real accounts only (no /api/eval actors)."""
    suffix = uuid.uuid4().hex[:8]

    async def register(role: str) -> dict:
        resp = await api.post(
            "/api/auth/register",
            json={
                "role": role,
                "name": f"Real {role}",
                "email": f"{role}-{suffix}@example.com",
                "password": "s3cret-pass",
                "lat": 12.9,
                "lng": 77.6,
            },
            headers={"X-Forwarded-For": f"10.9.{int(suffix[:2], 16)}.{int(suffix[2:4], 16)}"},
        )
        assert resp.status_code == 201, resp.text
        return {"id": resp.json()["user"]["id"], "token": resp.json()["token"]}

    restaurant, customer = await register("restaurant"), await register("customer")
    url = f"/api/restaurants/{restaurant['id']}/menu"
    saved = await api.put(url, json={"items": [{"name": " Masala Dosa ", "price": 119}]}, headers=auth(restaurant))
    assert saved.status_code == 200, saved.text
    dish = saved.json()["menu"][0]
    assert dish["name"] == "Masala Dosa" and dish["id"]

    order = await create_order(api, customer, restaurant, items=[{"item_id": dish["id"], "name": dish["name"], "quantity": 2}])
    assert order.status_code == 201, order.text
    assert order.json()["total"] == 238

    assert (await api.put(url, json={"items": []}, headers=auth(customer))).status_code == 403
    duplicate = await api.put(url, json={"items": [{"name": "A", "price": 1}, {"name": "a", "price": 2}]}, headers=auth(restaurant))
    assert duplicate.status_code == 422
    other = await create_actors(api, restaurants=1)
    stolen = await api.put(url, json={"items": []}, headers=auth(other["restaurants"][0]))
    assert stolen.status_code == 403
