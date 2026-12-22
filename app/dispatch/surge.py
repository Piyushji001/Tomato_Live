"""Surge detection (bonus): demand vs supply around a point.

factor = READY-but-unassigned orders nearby / online riders nearby with a free slot.
When factor >= SURGE_THRESHOLD the dispatcher (a) searches the wider radius
straight away and (b) doubles the batching bonus, so scarce riders carry two
orders on one route instead of leaving orders waiting.
"""

from __future__ import annotations

from typing import Any

import asyncpg

from app import db
from app.config import settings
from app.geo import bounding_box, haversine_km


def surge_factor(waiting_orders: int, available_riders: int) -> float:
    return round(max(1.0, waiting_orders / max(1, available_riders)), 2)


def surge_level(factor: float) -> str:
    return "high" if settings.surge_enabled and factor >= settings.surge_threshold else "normal"


async def count_waiting_orders(conn: asyncpg.Connection | asyncpg.Pool, lat: float, lng: float, radius_km: float) -> int:
    """READY orders with no rider whose restaurant is within radius_km (bounding box in SQL, exact circle in Python)."""
    min_lat, max_lat, min_lng, max_lng = bounding_box(lat, lng, radius_km)
    rows = await conn.fetch(
        "SELECT pickup_lat, pickup_lng FROM orders "
        "WHERE status = 'READY' AND rider_id IS NULL "
        "AND pickup_lat BETWEEN $1 AND $2 AND pickup_lng BETWEEN $3 AND $4",
        min_lat,
        max_lat,
        min_lng,
        max_lng,
    )
    return sum(1 for r in rows if haversine_km(lat, lng, r["pickup_lat"], r["pickup_lng"]) <= radius_km)


async def surge_snapshot(lat: float, lng: float, radius_km: float | None = None) -> dict[str, Any]:
    """Demand/supply picture around a point (used by GET /api/ops/surge)."""
    from app.dispatch.candidates import load_candidates, nearby_online_riders  # local import avoids a cycle

    radius = radius_km or settings.dispatch_radius_km
    async with db.pool().acquire() as conn:
        waiting = await count_waiting_orders(conn, lat, lng, radius)
        nearby, _ = await nearby_online_riders((lat, lng), radius, count=None)  # ops view: everyone in the radius
        available = len(await load_candidates(conn, nearby))
    factor = surge_factor(waiting, available)
    return {
        "waiting_orders": waiting,
        "available_riders": available,
        "factor": factor,
        "level": surge_level(factor),
        "radius_km": radius,
    }
