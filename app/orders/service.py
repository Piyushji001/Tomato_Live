"""Order use-cases: create (idempotent), read, list, and status transitions.

Concurrency rules used here:
  * Every status change locks the order row first (SELECT ... FOR UPDATE), so two
    concurrent transitions on one order are serialised and the second one sees
    the first one's result.
  * Lock order inside a transaction is always orders -> dispatch_offers -> riders
    (see app/dispatch/slots.py), which rules out deadlocks with the dispatcher.
  * Redis publishes / queue pushes happen only after COMMIT.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import asyncpg

from app import db
from app.audit import add_order_event
from app.common import is_uuid, new_id, utcnow
from app.config import settings
from app.dispatch import queue
from app.dispatch.slots import cancel_pending_offers, release_rider_slot
from app.errors import AppError, bad_request, conflict, forbidden, not_found, unauthorized, unprocessable
from app.metrics import ORDER_TRANSITIONS, ORDERS_CREATED
from app.orders.schemas import OrderCreateIn, price_items
from app.orders.serializers import event_to_dict
from app.orders.state_machine import (
    ACCEPTED,
    CANCELLED,
    DELIVERED,
    PICKED_UP,
    READY,
    TransitionError,
    normalize_status,
    validate_transition,
)
from app.security import Principal
from app.tracking.eta import estimate_eta
from app.tracking.publisher import publish_order_status, remove_rider_order

log = logging.getLogger("tomato.orders")

PROMISE_BUFFER = timedelta(minutes=5)
MAX_IDEMPOTENCY_KEY_LENGTH = 200

# Column that records when an order entered each status.
STATUS_TIMESTAMP = {
    ACCEPTED: "accepted_at",
    READY: "ready_at",
    PICKED_UP: "picked_up_at",
    DELIVERED: "delivered_at",
    CANCELLED: "cancelled_at",
}


def _as_app_error(exc: TransitionError) -> AppError:
    return AppError(exc.status_code, exc.code, exc.message, exc.details)


# --------------------------------------------------------------------------- reads


async def _can_view(executor: Any, principal: Principal, order: asyncpg.Record) -> bool:
    """Who may see an order: admin, its customer, its restaurant, its rider (assigned or offered)."""
    if principal.is_admin:
        return True
    if principal.role == "customer":
        return str(order["customer_id"]) == principal.id
    if principal.role == "restaurant":
        return str(order["restaurant_id"]) == principal.id
    if principal.role == "rider":
        if order["rider_id"] is not None and str(order["rider_id"]) == principal.id:
            return True
        offered = await executor.fetchval(
            "SELECT 1 FROM dispatch_offers WHERE order_id = $1 AND rider_id = $2 LIMIT 1", order["id"], principal.id
        )
        return offered is not None
    return False


async def get_order_for_principal(principal: Principal, order_id: str, conn: asyncpg.Connection | None = None) -> asyncpg.Record:
    """Load an order the caller is allowed to see. 404 ORDER_NOT_FOUND / 403 NOT_YOUR_ORDER."""
    if not is_uuid(order_id):
        raise not_found("order")
    executor = conn or db.pool()
    order = await executor.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if order is None:
        raise not_found("order")
    if not await _can_view(executor, principal, order):
        raise forbidden("This order does not belong to you", code="NOT_YOUR_ORDER")
    return order


async def load_timeline(order_id: str) -> list[dict[str, Any]]:
    rows = await db.pool().fetch("SELECT * FROM order_events WHERE order_id = $1 ORDER BY id", order_id)
    return [event_to_dict(r) for r in rows]


async def list_orders(principal: Principal, status: str | None, limit: int, offset: int) -> list[asyncpg.Record]:
    status_filter = None
    if status:
        try:
            status_filter = normalize_status(status)
        except TransitionError as exc:
            raise _as_app_error(exc) from exc
    owner_column = {"customer": "customer_id", "restaurant": "restaurant_id", "rider": "rider_id"}.get(principal.role)
    if owner_column is None:  # admin
        return await db.pool().fetch(
            "SELECT * FROM orders WHERE ($1::text IS NULL OR status = $1) ORDER BY created_at DESC LIMIT $2 OFFSET $3",
            status_filter,
            limit,
            offset,
        )
    return await db.pool().fetch(
        f"SELECT * FROM orders WHERE {owner_column} = $4 AND ($1::text IS NULL OR status = $1) "
        "ORDER BY created_at DESC LIMIT $2 OFFSET $3",
        status_filter,
        limit,
        offset,
        principal.id,
    )


# --------------------------------------------------------------------------- create


def request_fingerprint(body: Any) -> str:
    """Stable hash of the JSON body: same key + same body = replay; same key + different body = misuse."""
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def validate_idempotency_key(key: str | None) -> str:
    if key is None or not key.strip():
        raise bad_request("IDEMPOTENCY_KEY_REQUIRED", "The Idempotency-Key header is required for POST /api/orders")
    key = key.strip()
    if len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise bad_request("IDEMPOTENCY_KEY_INVALID", f"Idempotency-Key must be at most {MAX_IDEMPOTENCY_KEY_LENGTH} characters")
    return key


async def create_order(principal: Principal, body: OrderCreateIn, raw_body: Any, idempotency_key: str) -> tuple[asyncpg.Record, bool]:
    """Create an order exactly once per (customer, Idempotency-Key).

    Returns (order_row, replayed). The idempotency row and the order are written
    in ONE transaction. A concurrent request with the same key blocks on the
    primary key of idempotency_keys until we commit, then sees our row and
    returns the same order instead of creating a second one.
    """
    if not is_uuid(body.restaurant_id):
        raise not_found("restaurant")
    request_hash = request_fingerprint(raw_body)

    async with db.pool().acquire() as conn:
        restaurant = await conn.fetchrow("SELECT id, lat, lng, menu FROM users WHERE id = $1 AND role = 'restaurant'", body.restaurant_id)
        if restaurant is None:
            raise not_found("restaurant")
        if restaurant["lat"] is None or restaurant["lng"] is None:
            raise unprocessable("RESTAURANT_LOCATION_MISSING", "The restaurant has no location configured")
        customer = await conn.fetchrow("SELECT id, lat, lng FROM users WHERE id = $1 AND role = 'customer'", principal.id)
        if customer is None:
            raise unauthorized("Customer account not found", code="ACCOUNT_NOT_FOUND")

        lines, subtotal = price_items(body.items, restaurant["menu"], body.total)
        if body.dropoff is not None:
            dropoff = (body.dropoff.lat, body.dropoff.lng)
        elif customer["lat"] is not None and customer["lng"] is not None:
            dropoff = (customer["lat"], customer["lng"])
        else:
            raise unprocessable("DROPOFF_REQUIRED", "Provide delivery_location {lat, lng} (no saved address on your account)")
        pickup = (restaurant["lat"], restaurant["lng"])
        prep_minutes = body.prep_minutes or settings.default_prep_minutes

        now = utcnow()
        eta = estimate_eta(
            status="PLACED",
            now=now,
            pickup=pickup,
            dropoff=dropoff,
            rider_pos=None,
            has_rider=False,
            accepted_at=None,
            picked_up_at=None,
            prep_minutes=prep_minutes,
            speed_kmph=settings.rider_speed_kmph,
            road_factor=settings.road_factor,
        )
        promised_at = now + timedelta(seconds=eta.seconds or 0) + PROMISE_BUFFER

        order_id = new_id()
        async with conn.transaction():
            claimed = await conn.fetchval(
                "INSERT INTO idempotency_keys (customer_id, key, request_hash, order_id) VALUES ($1, $2, $3, $4) "
                "ON CONFLICT (customer_id, key) DO NOTHING RETURNING order_id",
                principal.id,
                idempotency_key,
                request_hash,
                order_id,
            )
            if claimed is None:
                existing = await conn.fetchrow(
                    "SELECT request_hash, order_id FROM idempotency_keys WHERE customer_id = $1 AND key = $2",
                    principal.id,
                    idempotency_key,
                )
                if existing["request_hash"] != request_hash:
                    raise unprocessable(
                        "IDEMPOTENCY_KEY_REUSED",
                        "This Idempotency-Key was already used with a different request body",
                        {"order_id": str(existing["order_id"])},
                    )
                order = await conn.fetchrow("SELECT * FROM orders WHERE id = $1", existing["order_id"])
                return order, True

            order = await conn.fetchrow(
                """
                INSERT INTO orders (id, customer_id, restaurant_id, status, payment_status, items, subtotal, delivery_fee,
                                    total, currency, pickup_lat, pickup_lng, dropoff_lat, dropoff_lng, notes,
                                    prep_minutes, promised_at)
                VALUES ($1, $2, $3, 'PLACED', 'PENDING', $4, $5, 0, $5, 'INR', $6, $7, $8, $9, $10, $11, $12)
                RETURNING *
                """,
                order_id,
                principal.id,
                body.restaurant_id,
                lines,
                subtotal,
                pickup[0],
                pickup[1],
                dropoff[0],
                dropoff[1],
                body.notes,
                prep_minutes,
                promised_at,
            )
            await add_order_event(
                conn,
                order_id,
                "CREATED",
                to_status="PLACED",
                actor_role=principal.role,
                actor_id=principal.id,
                data={"total": str(subtotal), "items": len(lines), "idempotency_key": idempotency_key},
            )

    ORDERS_CREATED.inc()
    await publish_order_status(order, "CREATED")
    return order, False


# --------------------------------------------------------------------------- transitions


@dataclass
class _AfterCommit:
    """Side effects to run once the transaction has committed."""

    enqueue_dispatch: bool = False
    cleared_offer_ids: list[str] = field(default_factory=list)
    release_rider_order: str | None = None  # rider id whose Redis active-order set must drop this order


async def change_status(principal: Principal, order_id: str, target_raw: str, reason: str | None) -> asyncpg.Record:
    """Apply one state-machine transition (rules: app/orders/state_machine.py; guards and side effects below)."""
    try:
        target = normalize_status(target_raw)
    except TransitionError as exc:
        raise _as_app_error(exc) from exc
    if not is_uuid(order_id):
        raise not_found("order")

    async def _transaction() -> tuple[asyncpg.Record, str, _AfterCommit]:
        after = _AfterCommit()
        async with db.pool().acquire() as conn, conn.transaction():
            order = await conn.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", order_id)
            if order is None:
                raise not_found("order")
            if not await _can_view(conn, principal, order):
                raise forbidden("This order does not belong to you", code="NOT_YOUR_ORDER")
            current = order["status"]
            try:
                validate_transition(current, target, principal.role)
            except TransitionError as exc:
                raise _as_app_error(exc) from exc

            rider_id = str(order["rider_id"]) if order["rider_id"] else None
            payment_status = order["payment_status"]

            if target == ACCEPTED and payment_status != "PAID":
                raise conflict(
                    "PAYMENT_REQUIRED", "The order can only be accepted after payment succeeds", {"payment_status": payment_status}
                )

            if target in (PICKED_UP, DELIVERED):
                if rider_id is None:
                    raise conflict("RIDER_NOT_ASSIGNED", "No rider has been assigned to this order yet")
                if principal.role == "rider" and rider_id != principal.id:
                    raise forbidden("Only the assigned rider can do this", code="NOT_ASSIGNED_RIDER")

            if target == DELIVERED:
                await release_rider_slot(conn, rider_id)
                after.release_rider_order = rider_id

            if target == READY:
                after.enqueue_dispatch = True

            if target == CANCELLED:
                cancelled = await cancel_pending_offers(conn, order_id)
                after.cleared_offer_ids = [c["offer_id"] for c in cancelled]
                if rider_id is not None and current == READY:
                    await release_rider_slot(conn, rider_id)
                    after.release_rider_order = rider_id
                if payment_status == "PAID":
                    payment_status = "REFUND_REQUIRED"

            ts_column = STATUS_TIMESTAMP[target]  # fixed whitelist, safe to interpolate
            updated = await conn.fetchrow(
                f"""
                UPDATE orders SET
                    status = $2,
                    {ts_column} = clock_timestamp(),
                    updated_at = clock_timestamp(),
                    version = version + 1,
                    payment_status = $3,
                    cancel_reason = CASE WHEN $2 = 'CANCELLED' THEN $4 ELSE cancel_reason END,
                    cancelled_by = CASE WHEN $2 = 'CANCELLED' THEN $5 ELSE cancelled_by END,
                    next_dispatch_at = CASE
                        WHEN $2 = 'READY' THEN clock_timestamp() + interval '3 seconds'
                        WHEN $2 = 'CANCELLED' THEN NULL
                        ELSE next_dispatch_at END
                WHERE id = $1
                RETURNING *
                """,
                order_id,
                target,
                payment_status,
                reason,
                principal.role,
            )
            await add_order_event(
                conn,
                order_id,
                "STATUS_CHANGED",
                from_status=current,
                to_status=target,
                actor_role=principal.role,
                actor_id=principal.id,
                data={"reason": reason} if reason else {},
            )
            return updated, current, after

    updated, previous, after = await db.with_retry(_transaction)

    # ---- after commit: Redis side effects (never fail the request) ----
    if after.cleared_offer_ids:
        await queue.clear_offer_timeouts(*after.cleared_offer_ids)
    if after.release_rider_order:
        await remove_rider_order(after.release_rider_order, order_id)
    if after.enqueue_dispatch:
        await queue.enqueue_dispatch(order_id, "ready")
    ORDER_TRANSITIONS.labels(updated["status"]).inc()
    await publish_order_status(updated, "STATUS_CHANGED", {"from_status": previous, "reason": reason})
    return updated
