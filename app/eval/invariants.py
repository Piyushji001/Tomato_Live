"""Consistency checks that prove dispatch is safe. Exposed via /api/eval/invariants and /api/ops/invariants."""

from __future__ import annotations

from typing import Any

from app import db


async def check_invariants() -> dict[str, Any]:
    async with db.pool().acquire() as conn:
        # 1. An order must never have more than one accepted offer (also enforced by a unique index).
        multi_accept = await conn.fetch(
            "SELECT order_id, count(*) AS n FROM dispatch_offers WHERE status = 'ACCEPTED' "
            "GROUP BY order_id HAVING count(*) > 1 LIMIT 50"
        )
        # 2. orders.rider_id must be the rider of the accepted offer.
        rider_mismatch = await conn.fetch(
            "SELECT o.id, o.rider_id, d.rider_id AS offer_rider FROM orders o "
            "JOIN dispatch_offers d ON d.order_id = o.id AND d.status = 'ACCEPTED' "
            "WHERE o.rider_id IS DISTINCT FROM d.rider_id LIMIT 50"
        )
        # 3. A rider can never exceed capacity (also enforced by a CHECK constraint).
        over_capacity = await conn.fetch(
            "SELECT r.id, r.capacity, count(o.id) AS active FROM riders r "
            "JOIN orders o ON o.rider_id = r.id AND o.status IN ('READY', 'PICKED_UP') "
            "GROUP BY r.id, r.capacity HAVING count(o.id) > r.capacity LIMIT 50"
        )
        # 4. slots_used must equal pending offers + active orders (bookkeeping is exact).
        slot_drift = await conn.fetch(
            """
            SELECT r.id, r.slots_used,
                   (SELECT count(*) FROM dispatch_offers d WHERE d.rider_id = r.id AND d.status = 'PENDING') AS pending,
                   (SELECT count(*) FROM orders o WHERE o.rider_id = r.id AND o.status IN ('READY', 'PICKED_UP')) AS active
            FROM riders r
            WHERE r.slots_used <> (SELECT count(*) FROM dispatch_offers d WHERE d.rider_id = r.id AND d.status = 'PENDING')
                               + (SELECT count(*) FROM orders o WHERE o.rider_id = r.id AND o.status IN ('READY', 'PICKED_UP'))
            LIMIT 50
            """
        )
        # 5. More than one pending offer for an order (also enforced by a unique index).
        multi_pending = await conn.fetch(
            "SELECT order_id, count(*) AS n FROM dispatch_offers WHERE status = 'PENDING' " "GROUP BY order_id HAVING count(*) > 1 LIMIT 50"
        )
        totals = await conn.fetchrow(
            "SELECT count(*) AS orders, "
            "count(*) FILTER (WHERE rider_id IS NOT NULL) AS assigned, "
            "count(*) FILTER (WHERE status = 'DELIVERED') AS delivered FROM orders"
        )

    def rows(rs: list) -> list[dict[str, Any]]:
        return [{k: (str(v) if k.endswith("id") or k == "offer_rider" else v) for k, v in dict(r).items()} for r in rs]

    checks = {
        "orders_with_multiple_accepted_offers": rows(multi_accept),
        "orders_with_multiple_pending_offers": rows(multi_pending),
        "orders_rider_differs_from_accepted_offer": rows(rider_mismatch),
        "riders_over_capacity": rows(over_capacity),
        "riders_slot_bookkeeping_drift": rows(slot_drift),
    }
    return {
        "ok": all(len(v) == 0 for v in checks.values()),
        "totals": dict(totals) if totals else {},
        "violations": checks,
    }
