"""Order API: POST/GET /api/orders, GET /api/orders/{id}, POST /api/orders/{id}/status."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from app.errors import error_responses
from app.orders import service
from app.orders.schemas import OrderCreateIn, StatusUpdateIn
from app.orders.serializers import order_to_dict
from app.ratelimit import rate_limit
from app.security import Principal, get_principal, require_roles
from app.support.tools import classify_order_delay
from app.tracking.publisher import snapshot

log = logging.getLogger("tomato.orders")

router = APIRouter(prefix="/api/orders", tags=["orders"], dependencies=[rate_limit("api")])

ORDER_EXAMPLE: dict[str, Any] = {
    "id": "0b8f6a3e-2f7c-4a63-9a4e-3c1f2d9e7b10",
    "status": "PLACED",
    "total": 447.0,
    "subtotal": 447.0,
    "delivery_fee": 0.0,
    "currency": "INR",
    "payment_status": "PENDING",
    "customer_id": "c2d1...",
    "restaurant_id": "6f1c...",
    "rider_id": None,
    "items": [
        {"name": "Margherita Pizza", "item_id": None, "quantity": 1, "unit_price": 249.0, "line_total": 249.0},
        {"name": "Cold Coffee", "item_id": None, "quantity": 2, "unit_price": 99.0, "line_total": 198.0},
    ],
    "pickup": {"lat": 12.97, "lng": 77.59},
    "dropoff": {"lat": 12.93, "lng": 77.62},
    "promised_at": "2026-12-21T13:45:00Z",
    "dispatch": {"state": "NOT_STARTED", "attempts": 0, "batched_with": None},
    "tracking": {"sse_url": "/api/orders/0b8f6a3e-2f7c-4a63-9a4e-3c1f2d9e7b10/track"},
}


def _example(description: str, example: Any) -> dict[str, Any]:
    return {"description": description, "content": {"application/json": {"example": example}}}


@router.post(
    "",
    status_code=201,
    summary="Create an order (idempotent)",
    description=(
        "Customer only. Requires an `Idempotency-Key` header: retrying with the same key and body returns the same "
        "order (header `Idempotent-Replayed: true`); the same key with a different body is rejected with 422. "
        "Prices: per-item `price` (alias `unit_price`) or looked up from the restaurant menu. "
        "Drop-off: `delivery_location {lat,lng}` or the customer's saved location. The order starts `PLACED` with "
        "`payment_status=PENDING`; it can only be accepted after the payment webhook succeeds."
    ),
    responses={201: _example("Order created (or replayed)", ORDER_EXAMPLE), **error_responses(400, 401, 403, 404, 422, 429)},
)
async def create_order(
    request: Request,
    response: Response,
    body: OrderCreateIn,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", description="Unique per logical order, e.g. a UUID"),
    principal: Principal = Depends(require_roles("customer")),
) -> dict[str, Any]:
    key = service.validate_idempotency_key(idempotency_key)
    raw_body = await request.json()
    order, replayed = await service.create_order(principal, body, raw_body, key)
    response.headers["Location"] = f"/api/orders/{order['id']}"
    if replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return order_to_dict(order)


@router.get(
    "",
    summary="List my orders",
    description="Customers see their orders, restaurants theirs, riders the ones assigned to them, admins everything.",
    responses=error_responses(401, 422, 429),
)
async def list_orders(
    status: str | None = Query(default=None, description="Filter by status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    rows = await service.list_orders(principal, status, limit, offset)
    return {"orders": [order_to_dict(r) for r in rows], "limit": limit, "offset": offset}


@router.get(
    "/{order_id}",
    summary="Get an order (with rider position, live ETA and timeline)",
    responses={200: _example("The order", ORDER_EXAMPLE), **error_responses(401, 403, 404, 429)},
)
async def get_order(order_id: str, principal: Principal = Depends(get_principal)) -> dict[str, Any]:
    order = await service.get_order_for_principal(principal, order_id)
    try:
        live = await snapshot(order)
    except Exception:  # noqa: BLE001 - Redis down: still return the order from Postgres
        log.warning("tracking snapshot unavailable for order %s", order_id, exc_info=True)
        live = {"rider": None, "eta": None}
    data = order_to_dict(order, eta=live["eta"], timeline=await service.load_timeline(str(order["id"])))
    data["rider"] = live["rider"]
    try:
        # Same rule-based delay classification ops and AI support use (code, is_late, minutes_late, evidence).
        data["delay"] = await classify_order_delay(order)
    except Exception:  # noqa: BLE001 - never fail the read because of the classifier
        log.warning("delay classification unavailable for order %s", order_id, exc_info=True)
        data["delay"] = None
    return data


@router.post(
    "/{order_id}/status",
    summary="Move the order through its state machine",
    description=(
        "`PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`, plus `CANCELLED` from PLACED/ACCEPTED/READY.\n\n"
        "* ACCEPTED, READY: the order's restaurant (or admin). ACCEPTED requires `payment_status=PAID`.\n"
        "* PICKED_UP: the assigned rider, the restaurant confirming handover, or admin.\n"
        "* DELIVERED: the assigned rider (or admin).\n"
        "* CANCELLED: customer (PLACED only), restaurant (PLACED/ACCEPTED), admin (up to READY).\n\n"
        "Illegal transitions return 409 `INVALID_TRANSITION` with the allowed next states."
    ),
    responses={
        200: _example("Updated order", {**ORDER_EXAMPLE, "status": "ACCEPTED", "payment_status": "PAID"}),
        **error_responses(401, 403, 404, 409, 422, 429),
    },
)
async def update_status(order_id: str, body: StatusUpdateIn, principal: Principal = Depends(get_principal)) -> dict[str, Any]:
    order = await service.change_status(principal, order_id, body.status, body.reason)
    return order_to_dict(order)
