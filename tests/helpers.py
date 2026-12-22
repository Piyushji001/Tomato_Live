"""Shared helpers for integration tests (mirror what the evaluators' tests do)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

WEBHOOK_SECRET = "whsec_aiopen_r2_test"
ADMIN_EMAIL = "admin@tomato.test"
ADMIN_PASSWORD = "admin-pass-123"

DEFAULT_ITEMS = [
    {"name": "Margherita Pizza", "quantity": 1, "price": 249.0},
    {"name": "Cold Coffee", "quantity": 2, "price": 99.0},
]  # total = 447.0


def unique_point() -> dict[str, float]:
    """A random city-sized spot on the globe so concurrent tests never share riders (dispatch radius is a few km)."""
    return {"lat": round(random.uniform(-55, 55), 5), "lng": round(random.uniform(-170, 170), 5)}


def auth(token_or_actor: str | dict[str, Any]) -> dict[str, str]:
    token = token_or_actor["token"] if isinstance(token_or_actor, dict) else token_or_actor
    return {"Authorization": f"Bearer {token}"}


async def create_actors(
    api: httpx.AsyncClient,
    riders: int = 0,
    restaurants: int = 0,
    customers: int = 0,
    near: dict[str, float] | None = None,
    capacity: int = 2,
    spread_km: float | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "riders": riders,
        "restaurants": restaurants,
        "customers": customers,
        "near": near or unique_point(),
        "rider_capacity": capacity,
    }
    if spread_km is not None:
        body["spread_km"] = spread_km
    resp = await api.post("/api/eval/actors", json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    data["near"] = body["near"]
    return data


def sign(raw: bytes, secret: str = WEBHOOK_SECRET, t: int | None = None) -> str:
    t = int(time.time()) if t is None else t
    digest = hmac.new(secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    return f"t={t},v1={digest}"


async def send_webhook(
    api: httpx.AsyncClient,
    event: dict[str, Any],
    *,
    t: int | None = None,
    secret: str = WEBHOOK_SECRET,
    signature: str | None = None,
) -> httpx.Response:
    raw = json.dumps(event).encode()
    header = signature if signature is not None else sign(raw, secret, t)
    return await api.post("/api/payments/webhook", content=raw, headers={"X-Signature": header, "Content-Type": "application/json"})


def payment_event(order: dict[str, Any], event_id: str | None = None, amount: Any = None) -> dict[str, Any]:
    return {
        "id": event_id or f"evt_{uuid.uuid4().hex}",
        "type": "payment.succeeded",
        "data": {"order_id": order["id"], "amount": order["total"] if amount is None else amount},
    }


async def pay(api: httpx.AsyncClient, order: dict[str, Any]) -> httpx.Response:
    return await send_webhook(api, payment_event(order))


async def create_order(
    api: httpx.AsyncClient,
    customer: dict[str, Any],
    restaurant: dict[str, Any],
    *,
    key: str | None = None,
    items: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {"restaurant_id": restaurant["id"], "items": items or DEFAULT_ITEMS}
    if extra:
        body.update(extra)
    headers = {**auth(customer), "Idempotency-Key": key or uuid.uuid4().hex}
    return await api.post("/api/orders", json=body, headers=headers)


async def set_status(api: httpx.AsyncClient, order_id: str, actor: dict[str, Any] | str, status: str, **extra: Any) -> httpx.Response:
    return await api.post(f"/api/orders/{order_id}/status", json={"status": status, **extra}, headers=auth(actor))


async def get_order(api: httpx.AsyncClient, order_id: str, actor: dict[str, Any] | str) -> dict[str, Any]:
    resp = await api.get(f"/api/orders/{order_id}", headers=auth(actor))
    assert resp.status_code == 200, resp.text
    return resp.json()


async def place_ready_order(api: httpx.AsyncClient, customer: dict[str, Any], restaurant: dict[str, Any], **kw: Any) -> dict[str, Any]:
    """Create -> pay -> restaurant accepts -> READY. Returns the order JSON (status READY)."""
    resp = await create_order(api, customer, restaurant, **kw)
    assert resp.status_code == 201, resp.text
    order = resp.json()
    paid = await pay(api, order)
    assert paid.status_code == 200, paid.text
    accepted = await set_status(api, order["id"], restaurant, "ACCEPTED")
    assert accepted.status_code == 200, accepted.text
    ready = await set_status(api, order["id"], restaurant, "READY")
    assert ready.status_code == 200, ready.text
    return ready.json()


async def ping(api: httpx.AsyncClient, rider: dict[str, Any], lat: float, lng: float, **extra: Any) -> httpx.Response:
    return await api.post(f"/api/riders/{rider['id']}/location", json={"lat": lat, "lng": lng, **extra}, headers=auth(rider))


async def get_offers(api: httpx.AsyncClient, rider: dict[str, Any]) -> list[dict[str, Any]]:
    resp = await api.get(f"/api/riders/{rider['id']}/offers", headers=auth(rider))
    assert resp.status_code == 200, resp.text
    return resp.json()["offers"]


async def accept_offer(api: httpx.AsyncClient, rider: dict[str, Any], offer_id: str) -> httpx.Response:
    return await api.post(f"/api/riders/{rider['id']}/offers/{offer_id}/accept", headers=auth(rider))


async def admin_token(api: httpx.AsyncClient) -> str:
    resp = await api.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


async def wait_until(fn: Callable[[], Awaitable[Any]], timeout: float = 10.0, interval: float = 0.1) -> Any:
    """Poll an async function until it returns something truthy; return that value (or raise TimeoutError)."""
    deadline = time.monotonic() + timeout
    while True:
        value = await fn()
        if value:
            return value
        if time.monotonic() > deadline:
            raise TimeoutError("condition not met in time")
        await asyncio.sleep(interval)


async def wait_for_offer(
    api: httpx.AsyncClient, riders: list[dict[str, Any]], order_id: str, timeout: float = 10.0
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Wait until one of `riders` has a pending offer for order_id; return (rider, offer)."""

    async def _find() -> tuple[dict[str, Any], dict[str, Any]] | None:
        for rider in riders:
            for offer in await get_offers(api, rider):
                if offer["order_id"] == order_id:
                    return rider, offer
        return None

    return await wait_until(_find, timeout=timeout, interval=0.15)
