"""Payment endpoints: the signed webhook and an in-process mock provider."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field

from app.errors import error_responses
from app.orders.service import get_order_for_principal
from app.payments import service
from app.ratelimit import rate_limit
from app.security import Principal, require_roles

router = APIRouter(prefix="/api/payments", tags=["payments"])

WEBHOOK_EXAMPLE = {
    "id": "evt_123",
    "type": "payment.succeeded",
    "data": {"order_id": "0b8f6a3e-2f7c-4a63-9a4e-3c1f2d9e7b10", "amount": 447.0},
}
RESULT_EXAMPLE = {
    "received": True,
    "duplicate": False,
    "event_id": "evt_123",
    "type": "payment.succeeded",
    "outcome": "applied",
    "order_id": "0b8f6a3e-2f7c-4a63-9a4e-3c1f2d9e7b10",
    "payment_status": "PAID",
}


@router.post(
    "/webhook",
    summary="Payment provider webhook (signed)",
    description=(
        'Header `X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>`.\n\n'
        "* Bad/forged signature -> 401 `SIGNATURE_INVALID`; missing/malformed header -> 400.\n"
        "* Timestamp outside the tolerance window (default 300s) -> 401 `SIGNATURE_TIMESTAMP_OUT_OF_TOLERANCE` "
        "(stale request / replay of an old capture).\n"
        "* Byte-identical replay inside the window (same event id and same signature) -> 409 `WEBHOOK_REPLAYED`.\n"
        "* Provider re-delivery (same event id, re-signed with a fresh timestamp) -> 200 with `duplicate: true` "
        "and no second effect (idempotent).\n"
        "* `payment.succeeded` marks the order `PAID`, which is what allows the restaurant to accept it. "
        "`amount` must equal the order `total` (major units) or `total*100` (minor units); otherwise the event is "
        "recorded and answered with 422 `PAYMENT_AMOUNT_MISMATCH`."
    ),
    openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"example": WEBHOOK_EXAMPLE}}}},
    responses={
        200: {"description": "Event received", "content": {"application/json": {"example": RESULT_EXAMPLE}}},
        **error_responses(400, 401, 409, 422),
    },
)
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
) -> dict[str, Any]:
    raw_body = await request.body()  # verify over the exact bytes received, before any JSON parsing
    return await service.handle_webhook(raw_body, x_signature)


class MockCheckoutIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=100)
    amount: Decimal | None = Field(default=None, ge=0, description="Override the amount (defaults to the order total)")


@router.post(
    "/mock/checkout",
    summary="Mock payment provider: pay an order",
    description="Builds a signed `payment.succeeded` event for the order and pushes it through the real webhook code path.",
    dependencies=[rate_limit("api")],
    responses={
        200: {"description": "Webhook result", "content": {"application/json": {"example": RESULT_EXAMPLE}}},
        **error_responses(401, 403, 404, 422, 429),
    },
)
async def mock_checkout(body: MockCheckoutIn, principal: Principal = Depends(require_roles("customer", "admin"))) -> dict[str, Any]:
    order = await get_order_for_principal(principal, body.order_id)
    return await service.mock_checkout(order, body.amount)
