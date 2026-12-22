"""Payment webhook processing: verify -> de-duplicate -> apply, all-or-nothing.

Idempotency: the event id is the PRIMARY KEY of webhook_events. We INSERT it in
the same transaction that updates the order, with ON CONFLICT DO NOTHING:
  * first delivery -> row inserted, order updated, both commit together
  * two deliveries at the same instant -> the second INSERT waits for the first
    transaction, then conflicts. Exactly-once effect.

When the event id is already known we look at the signature stored with it:
  * same verified signature  -> a captured request replayed byte-for-byte -> 409 WEBHOOK_REPLAYED
  * different signature      -> the provider re-delivered it with a fresh timestamp -> 200 {"duplicate": true}
(A replay with an old timestamp never gets this far: signature.py rejects it with 401.)

A payment whose amount does not match the order total is recorded (webhook_events
row + PAYMENT_AMOUNT_MISMATCH order event are committed) and answered with 422.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import asyncpg
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app import db
from app.audit import add_order_event
from app.common import is_uuid, money
from app.config import settings
from app.errors import AppError, bad_request, conflict, unprocessable
from app.metrics import PAYMENT_WEBHOOKS
from app.payments.signature import SignatureError, build_signature_header, verify_signature
from app.tracking.publisher import publish_order_status

log = logging.getLogger("tomato.payments")


class WebhookData(BaseModel):
    model_config = ConfigDict(extra="allow")
    order_id: str = Field(min_length=1, max_length=100)
    amount: Decimal | None = None

    @field_validator("order_id", mode="before")
    @classmethod
    def _order_id_str(cls, value: Any) -> Any:
        return str(value) if value is not None else value

    @field_validator("amount", mode="before")
    @classmethod
    def _amount(cls, value: Any) -> Any:
        if value is None or value == "":
            return None
        try:
            return Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError("amount must be a number") from exc


class WebhookEvent(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(min_length=1, max_length=200)
    type: str = Field(min_length=1, max_length=100)
    data: WebhookData


def _amount_matches(amount: Decimal, total: Decimal) -> bool:
    """Accept the major-unit amount (447.00) or minor units (44700 paise)."""
    return amount == total or amount == total * 100


async def handle_webhook(raw_body: bytes, signature_header: str | None) -> dict[str, Any]:
    """Entry point for both the real webhook route and the in-process mock provider."""
    try:
        verified = verify_signature(raw_body, signature_header, settings.payment_webhook_secret, settings.webhook_tolerance_seconds)
    except SignatureError as exc:
        log.warning("rejected webhook: %s", exc.code)
        raise AppError(exc.status_code, exc.code, exc.message) from exc
    try:
        payload = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise bad_request("INVALID_PAYLOAD", "Webhook body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise bad_request("INVALID_PAYLOAD", "Webhook body must be a JSON object")
    try:
        event = WebhookEvent.model_validate(payload)
    except ValidationError as exc:
        details = [{"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]} for e in exc.errors()]
        raise unprocessable("INVALID_EVENT", "Webhook event is missing required fields", details) from exc
    return await process_event(event, payload, verified.signature)


MAX_STORED_AMOUNT = Decimal("9999999999")  # NUMERIC(12,2) limit; absurd amounts are kept only in the raw payload


@dataclass
class _Processed:
    result: dict[str, Any]
    order: asyncpg.Record | None  # order row after processing (None if unknown order)
    publish_event: str | None = None  # tracking event to publish after commit
    replayed: bool = False  # same event id AND same signature as the first delivery


async def process_event(event: WebhookEvent, payload: dict[str, Any], signature: str) -> dict[str, Any]:
    order_id = event.data.order_id if is_uuid(event.data.order_id) else None
    amount = event.data.amount
    stored_amount = amount if amount is not None and abs(amount) <= MAX_STORED_AMOUNT else None

    async def _transaction() -> _Processed:
        async with db.pool().acquire() as conn, conn.transaction():
            inserted = await conn.fetchval(
                "INSERT INTO webhook_events (event_id, type, order_id, amount, outcome, payload, signature) "
                "VALUES ($1, $2, $3, $4, 'processing', $5, $6) ON CONFLICT (event_id) DO NOTHING RETURNING event_id",
                event.id,
                event.type,
                order_id,
                stored_amount,
                payload,
                signature,
            )
            if inserted is None:  # we have seen this event id before: never apply it twice
                previous = await conn.fetchrow("SELECT outcome, signature FROM webhook_events WHERE event_id = $1", event.id)
                order = await conn.fetchrow("SELECT * FROM orders WHERE id = $1", order_id) if order_id else None
                return _Processed(
                    result=_result(event, True, previous["outcome"], order["payment_status"] if order else None),
                    order=order,
                    replayed=previous["signature"] is not None and previous["signature"] == signature,
                )

            outcome, order, publish_event = await _apply(conn, event, order_id)
            await conn.execute("UPDATE webhook_events SET outcome = $2 WHERE event_id = $1", event.id, outcome)
            return _Processed(_result(event, False, outcome, order["payment_status"] if order else None), order, publish_event)

    processed = await db.with_retry(_transaction)
    result = processed.result
    log.info("webhook %s (%s) -> %s%s", event.id, event.type, result["outcome"], " [duplicate]" if result["duplicate"] else "")
    PAYMENT_WEBHOOKS.labels("replayed" if processed.replayed else "duplicate" if result["duplicate"] else result["outcome"]).inc()

    # Everything below runs after COMMIT, so the audit trail is kept even when we answer with an error.
    if processed.replayed:
        raise conflict(
            "WEBHOOK_REPLAYED",
            "This exact signed request was already processed; replays are rejected",
            {"event_id": event.id, "original_outcome": result["outcome"]},
        )
    if processed.publish_event and processed.order is not None:
        await publish_order_status(processed.order, processed.publish_event)
    if result["outcome"] == "amount_mismatch":
        raise unprocessable(
            "PAYMENT_AMOUNT_MISMATCH",
            "Payment amount does not match the order total; the order was not marked paid",
            {
                "event_id": event.id,
                "order_id": event.data.order_id,
                "expected_total": money(processed.order["total"]) if processed.order else None,
                "amount": float(amount) if amount is not None else None,
            },
        )
    return result


def _result(event: WebhookEvent, duplicate: bool, outcome: str, payment_status: str | None) -> dict[str, Any]:
    return {
        "received": True,
        "duplicate": duplicate,
        "event_id": event.id,
        "type": event.type,
        "outcome": outcome,
        "order_id": event.data.order_id,
        "payment_status": payment_status,
    }


async def _apply(conn: asyncpg.Connection, event: WebhookEvent, order_id: str | None) -> tuple[str, asyncpg.Record | None, str | None]:
    """Apply one new event. Returns (outcome, order_row_after, tracking_event_name_or_None)."""
    if event.type not in ("payment.succeeded", "payment.failed"):
        return "ignored", None, None
    if order_id is None:
        return "order_not_found", None, None
    order = await conn.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", order_id)
    if order is None:
        return "order_not_found", None, None

    actor = {"actor_role": "payment_provider", "actor_id": event.id}

    if event.type == "payment.failed":
        if order["payment_status"] != "PENDING":
            return "ignored", order, None
        updated = await conn.fetchrow(
            "UPDATE orders SET payment_status = 'FAILED', updated_at = clock_timestamp(), version = version + 1 "
            "WHERE id = $1 RETURNING *",
            order_id,
        )
        await add_order_event(conn, order_id, "PAYMENT_FAILED", data={"event_id": event.id}, **actor)
        return "applied", updated, "PAYMENT_FAILED"

    # payment.succeeded
    if order["payment_status"] in ("PAID", "REFUND_REQUIRED"):
        return "duplicate_payment", order, None

    amount = event.data.amount
    if settings.payment_strict_amount and amount is not None and not _amount_matches(amount, order["total"]):
        await add_order_event(
            conn,
            order_id,
            "PAYMENT_AMOUNT_MISMATCH",
            data={"event_id": event.id, "amount": str(amount), "total": str(order["total"])},
            **actor,
        )
        return "amount_mismatch", order, None

    if order["status"] == "CANCELLED":
        updated = await conn.fetchrow(
            "UPDATE orders SET payment_status = 'REFUND_REQUIRED', payment_ref = $2, paid_at = clock_timestamp(), "
            "updated_at = clock_timestamp(), version = version + 1 WHERE id = $1 RETURNING *",
            order_id,
            event.id,
        )
        await add_order_event(conn, order_id, "PAYMENT_AFTER_CANCEL", data={"event_id": event.id, "amount": str(amount)}, **actor)
        return "refund_required", updated, "PAYMENT_REFUND_REQUIRED"

    updated = await conn.fetchrow(
        "UPDATE orders SET payment_status = 'PAID', payment_ref = $2, paid_at = clock_timestamp(), "
        "updated_at = clock_timestamp(), version = version + 1 WHERE id = $1 RETURNING *",
        order_id,
        event.id,
    )
    await add_order_event(conn, order_id, "PAYMENT_SUCCEEDED", data={"event_id": event.id, "amount": str(amount)}, **actor)
    return "applied", updated, "PAYMENT_SUCCEEDED"


async def mock_checkout(order: asyncpg.Record, amount: Decimal | None = None) -> dict[str, Any]:
    """In-process mock payment provider: signs a payment.succeeded event and feeds it through the real webhook path.

    Checkout is refused up front for orders that cannot be paid, so a customer is never charged for a
    cancelled order (the webhook itself still records such late payments as REFUND_REQUIRED).
    """
    if order["status"] == "CANCELLED":
        raise conflict("ORDER_CANCELLED", "This order was cancelled and cannot be paid")
    if order["payment_status"] == "PAID":
        raise conflict("ALREADY_PAID", "This order is already paid")
    event = {
        "id": f"evt_mock_{uuid.uuid4().hex}",
        "type": "payment.succeeded",
        "data": {"order_id": str(order["id"]), "amount": money(order["total"]) if amount is None else float(amount)},
    }
    raw = json.dumps(event).encode()
    return await handle_webhook(raw, build_signature_header(settings.payment_webhook_secret, raw))
