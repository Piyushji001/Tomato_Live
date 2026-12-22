"""M1: JWT auth, roles, validation and the single error format."""

import time
import uuid

import jwt
import pytest

from tests.helpers import DEFAULT_ITEMS, auth, create_actors, create_order

pytestmark = pytest.mark.integration


def _assert_error(resp, status, code=None):
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == {"error"}
    assert {"code", "message", "details", "request_id"} <= set(body["error"])
    if code:
        assert body["error"]["code"] == code
    return body["error"]


async def test_missing_and_bad_tokens(api):
    _assert_error(await api.get("/api/orders"), 401, "UNAUTHORIZED")
    _assert_error(await api.get("/api/orders", headers={"Authorization": "Bearer garbage"}), 401, "INVALID_TOKEN")
    _assert_error(await api.get("/api/orders", headers={"Authorization": "Basic abc"}), 401)


async def test_expired_and_foreign_tokens(api, test_env):
    now = int(time.time())
    claims = {"sub": str(uuid.uuid4()), "role": "customer", "iat": now - 100, "exp": now - 10, "iss": "tomato-live"}
    expired = jwt.encode(claims, test_env["JWT_SECRET"], algorithm="HS256")
    _assert_error(await api.get("/api/orders", headers=auth(expired)), 401, "TOKEN_EXPIRED")
    foreign = jwt.encode({**claims, "exp": now + 100}, "some-other-secret-0123456789abcdef", algorithm="HS256")
    _assert_error(await api.get("/api/orders", headers=auth(foreign)), 401, "INVALID_TOKEN")
    bad_role = jwt.encode({**claims, "exp": now + 100, "role": "superuser"}, test_env["JWT_SECRET"], algorithm="HS256")
    _assert_error(await api.get("/api/orders", headers=auth(bad_role)), 401, "INVALID_TOKEN")


async def test_role_enforcement(api):
    a = await create_actors(api, riders=1, restaurants=1, customers=1)
    err = _assert_error(await create_order(api, a["riders"][0], a["restaurants"][0]), 403, "FORBIDDEN_ROLE")
    assert err["details"]["your_role"] == "rider"
    _assert_error(await api.post("/api/payments/mock/checkout", json={"order_id": str(uuid.uuid4())}, headers=auth(a["riders"][0])), 403)


async def test_validation_errors_share_format(api):
    a = await create_actors(api, restaurants=1, customers=1)
    headers = {**auth(a["customers"][0]), "Idempotency-Key": uuid.uuid4().hex}
    err = _assert_error(await api.post("/api/orders", json={"items": DEFAULT_ITEMS}, headers=headers), 422, "VALIDATION_ERROR")
    assert any("restaurant_id" in d["field"] for d in err["details"])
    _assert_error(
        await api.post("/api/orders", content=b"{not json", headers={**headers, "Content-Type": "application/json"}),
        422,
        "VALIDATION_ERROR",
    )
    _assert_error(
        await api.post(
            "/api/orders",
            json={"restaurant_id": a["restaurants"][0]["id"], "items": DEFAULT_ITEMS, "dropoff": {"lat": 200, "lng": 0}},
            headers=headers,
        ),
        422,
        "VALIDATION_ERROR",
    )
    _assert_error(
        await api.post("/api/auth/register", json={"role": "admin", "name": "x", "email": "a@b.co", "password": "12345678"}),
        422,
        "VALIDATION_ERROR",
    )


async def test_not_found_and_method_not_allowed_format(api):
    _assert_error(await api.get("/api/does-not-exist"), 404, "NOT_FOUND")
    _assert_error(await api.delete("/api/orders"), 405, "METHOD_NOT_ALLOWED")


async def test_request_id_is_echoed(api):
    resp = await api.get("/api/orders", headers={"X-Request-ID": "trace-123"})
    assert resp.headers["x-request-id"] == "trace-123"
    assert resp.json()["error"]["request_id"] == "trace-123"


async def test_register_login_and_order_with_saved_address(api):
    email = f"c-{uuid.uuid4().hex[:8]}@example.com"
    reg = await api.post(
        "/api/auth/register",
        json={"role": "customer", "name": "Asha", "email": email, "password": "s3cret-pass", "lat": 12.97, "lng": 77.59},
    )
    assert reg.status_code == 201, reg.text
    dup = await api.post("/api/auth/register", json={"role": "customer", "name": "Asha", "email": email.upper(), "password": "s3cret-pass"})
    _assert_error(dup, 409, "EMAIL_TAKEN")
    _assert_error(await api.post("/api/auth/login", json={"email": email, "password": "wrong-pass"}), 401, "INVALID_CREDENTIALS")
    login = await api.post("/api/auth/login", json={"email": email, "password": "s3cret-pass"})
    assert login.status_code == 200
    customer = {"id": login.json()["user"]["id"], "token": login.json()["token"]}

    rest_email = f"r-{uuid.uuid4().hex[:8]}@example.com"
    rest = await api.post(
        "/api/auth/register",
        json={"role": "restaurant", "name": "Dosa Point", "email": rest_email, "password": "s3cret-pass", "lat": 12.98, "lng": 77.6},
    )
    assert rest.status_code == 201, rest.text
    restaurant = {"id": rest.json()["user"]["id"], "token": rest.json()["token"]}
    resp = await create_order(api, customer, restaurant)
    assert resp.status_code == 201, resp.text
    assert resp.json()["dropoff"] == {"lat": 12.97, "lng": 77.59}


async def test_openapi_docs_expose_order_and_payment_contract(api):
    assert (await api.get("/docs")).status_code == 200
    spec = (await api.get("/openapi.json")).json()
    paths = spec["paths"]
    assert "post" in paths["/api/orders"] and "get" in paths["/api/orders/{order_id}"]
    assert "post" in paths["/api/orders/{order_id}/status"]
    assert "post" in paths["/api/payments/webhook"]
    params = {p["name"] for p in paths["/api/orders"]["post"].get("parameters", [])}
    assert "Idempotency-Key" in params
