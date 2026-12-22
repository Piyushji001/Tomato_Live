"""Rider capacity bookkeeping shared by orders (cancel/deliver) and dispatch.

riders.slots_used counts PENDING offers + assigned undelivered orders.
  * creating an offer      -> +1  (conditional: only if slots_used < capacity)
  * offer accepted         ->  0  (the reserved slot becomes the active order)
  * offer rejected/expired -> -1
  * order delivered        -> -1
  * order cancelled while a rider holds it (offer or assignment) -> -1

LOCK ORDER (prevents deadlocks): every transaction that touches more than one
of these tables locks rows in this order: orders -> dispatch_offers -> riders.
Callers of these helpers must already hold the order row lock (SELECT ... FOR UPDATE).
"""

from __future__ import annotations

from typing import Any

import asyncpg


async def reserve_rider_slot(conn: asyncpg.Connection, rider_id: str) -> bool:
    """Atomically take one slot if the rider has room. Returns False if the rider is full."""
    row = await conn.fetchrow(
        "UPDATE riders SET slots_used = slots_used + 1 WHERE id = $1 AND slots_used < capacity RETURNING id",
        rider_id,
    )
    return row is not None


async def release_rider_slot(conn: asyncpg.Connection, rider_id: str) -> None:
    await conn.execute("UPDATE riders SET slots_used = slots_used - 1 WHERE id = $1 AND slots_used > 0", rider_id)


async def cancel_pending_offers(conn: asyncpg.Connection, order_id: str) -> list[dict[str, Any]]:
    """Cancel any PENDING offer for the order and give the rider their slot back.

    Returns [{"offer_id", "rider_id"}] so the caller can clear the Redis timeout after commit.
    """
    rows = await conn.fetch(
        "UPDATE dispatch_offers SET status = 'CANCELLED', responded_at = clock_timestamp() "
        "WHERE order_id = $1 AND status = 'PENDING' RETURNING id, rider_id",
        order_id,
    )
    for row in rows:
        await release_rider_slot(conn, row["rider_id"])
    return [{"offer_id": str(r["id"]), "rider_id": str(r["rider_id"])} for r in rows]
