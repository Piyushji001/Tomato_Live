"""Append-only order audit trail (table order_events)."""

from __future__ import annotations

from typing import Any

import asyncpg


async def add_order_event(
    conn: asyncpg.Connection,
    order_id: str,
    type_: str,
    *,
    from_status: str | None = None,
    to_status: str | None = None,
    actor_role: str | None = None,
    actor_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Event types used across the system:
    CREATED, PAYMENT_SUCCEEDED, PAYMENT_FAILED, PAYMENT_AMOUNT_MISMATCH, PAYMENT_AFTER_CANCEL,
    STATUS_CHANGED (from_status/to_status set; cancellations too), OFFERED, OFFER_REJECTED,
    OFFER_EXPIRED, OFFER_CANCELLED, ASSIGNED, DISPATCH_NO_RIDER.
    """
    await conn.execute(
        "INSERT INTO order_events (order_id, type, from_status, to_status, actor_role, actor_id, data) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7)",
        order_id,
        type_,
        from_status,
        to_status,
        actor_role,
        actor_id,
        data or {},
    )
