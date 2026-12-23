"""Admin / ops endpoints: delay classification, safety invariants, surge, online riders, stats."""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

from fastapi import APIRouter, Depends, Query

from app import db, redis_client
from app.common import from_epoch_ms, is_uuid, iso, utcnow
from app.config import settings
from app.dispatch.queue import ensure_group
from app.dispatch.surge import surge_snapshot
from app.errors import AppError, error_responses
from app.eval.invariants import check_invariants
from app.eval.router import require_eval_enabled
from app.ratelimit import rate_limit
from app.redis_client import Keys
from app.security import Principal, require_roles
from app.support.tools import classify_order, offers_summary, public_delay, rider_locations

router = APIRouter(
    prefix="/api/ops",
    tags=["ops"],
    dependencies=[rate_limit("ops")],
    responses=error_responses(401, 403, 429),
)

admin_only = require_roles("admin")
OK_CODES = {"ON_TRACK", "DELIVERED_ON_TIME"}


@router.get("/delays", summary="Classify why open (and recently delivered) orders are late")
async def delays(
    only_late: bool = Query(True, description="Only orders that are late or have a delay reason"),
    limit: int = Query(100, ge=1, le=500),
    recent_minutes: int = Query(60, ge=0, le=1440, description="Also include orders delivered in the last N minutes"),
    _: Principal = Depends(admin_only),
) -> dict[str, Any]:
    rows = await db.pool().fetch(
        "SELECT * FROM orders WHERE status NOT IN ('DELIVERED', 'CANCELLED') "
        "OR (status = 'DELIVERED' AND delivered_at > now() - make_interval(mins => $1)) "
        "ORDER BY created_at DESC LIMIT 2000",
        recent_minutes,
    )
    orders = [dict(r) for r in rows]
    offers = await offers_summary([str(o["id"]) for o in orders])
    riders = await rider_locations([str(o["rider_id"]) for o in orders if o["rider_id"]])
    now = utcnow()
    summary: Counter[str] = Counter()
    items: list[dict[str, Any]] = []
    for order in orders:
        rider = riders.get(str(order["rider_id"])) if order["rider_id"] else None
        delay = classify_order(order, offers.get(str(order["id"])), rider, now)
        if only_late and not (delay["is_late"] or delay["code"] not in OK_CODES):
            continue
        summary[delay["code"]] += 1
        items.append(
            {
                "order_id": str(order["id"]),
                "status": order["status"],
                "restaurant_id": str(order["restaurant_id"]),
                "rider_id": str(order["rider_id"]) if order["rider_id"] else None,
                "promised_at": iso(order["promised_at"]),
                "delay": public_delay(delay),
            }
        )
    items.sort(key=lambda i: i["delay"]["minutes_late"] or 0, reverse=True)
    return {"generated_at": iso(now), "only_late": only_late, "summary": dict(summary), "count": len(items), "orders": items[:limit]}


@router.get(
    "/orders/{order_id}/delay", summary="Delay classification for one order, with per-stage timings", responses=error_responses(404)
)
async def order_delay(order_id: str, _: Principal = Depends(admin_only)) -> dict[str, Any]:
    if not is_uuid(order_id):
        raise AppError(404, "ORDER_NOT_FOUND", "Order not found")
    row = await db.pool().fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if row is None:
        raise AppError(404, "ORDER_NOT_FOUND", "Order not found")
    order = dict(row)
    offers = (await offers_summary([order_id])).get(order_id, {})
    rider = (await rider_locations([str(order["rider_id"])])).get(str(order["rider_id"])) if order["rider_id"] else None
    return {"order_id": order_id, "status": order["status"], "offers": offers, "delay": classify_order(order, offers, rider)}


@router.get("/invariants", summary="Proof of dispatch safety: no double assignment, no rider over capacity")
async def invariants(_: Principal = Depends(admin_only)) -> dict[str, Any]:
    return await check_invariants()


@router.get("/surge", summary="Demand vs supply around a point (drives surge-aware dispatch)")
async def surge(
    lat: float = Query(..., ge=-90, le=90),
    lng: float = Query(..., ge=-180, le=180),
    radius_km: float | None = Query(None, gt=0, le=50),
    _: Principal = Depends(admin_only),
) -> dict[str, Any]:
    return await surge_snapshot(lat, lng, radius_km)


@router.get("/riders/online", summary="Riders currently online (pinged within the offline window)")
async def riders_online(limit: int = Query(500, ge=1, le=500), _: Principal = Depends(admin_only)) -> dict[str, Any]:
    r = redis_client.client()
    cutoff_ms = (time.time() - settings.rider_offline_after_seconds) * 1000
    pipe = r.pipeline(transaction=False)
    pipe.zcount(Keys.RIDERS_LASTSEEN, cutoff_ms, "+inf")
    pipe.zrevrangebyscore(Keys.RIDERS_LASTSEEN, "+inf", cutoff_ms, start=0, num=limit, withscores=True)
    count, recent = await pipe.execute()
    ids = [rid for rid, _ in recent]
    positions = await r.geopos(Keys.RIDERS_GEO, *ids) if ids else []
    riders = []
    for (rid, score), pos in zip(recent, positions, strict=False):
        riders.append(
            {
                "id": rid,
                "lat": pos[1] if pos else None,
                "lng": pos[0] if pos else None,
                "last_seen_at": iso(from_epoch_ms(score)),
            }
        )
    return {"count": int(count), "riders": riders}


@router.get("/stats", summary="Order, dispatch and offer statistics")
async def stats(_: Principal = Depends(admin_only)) -> dict[str, Any]:
    async with db.pool().acquire() as conn:
        by_status = await conn.fetch("SELECT status, count(*) AS n FROM orders GROUP BY status")
        by_payment = await conn.fetch("SELECT payment_status, count(*) AS n FROM orders GROUP BY payment_status")
        offers = await conn.fetch("SELECT status, count(*) AS n FROM dispatch_offers GROUP BY status")
        timing = await conn.fetchrow(
            "SELECT avg(extract(epoch FROM assigned_at - ready_at)) AS ready_to_assigned, "
            "avg(extract(epoch FROM delivered_at - assigned_at)) AS assigned_to_delivered, "
            "avg(extract(epoch FROM delivered_at - created_at)) AS placed_to_delivered "
            "FROM orders WHERE assigned_at IS NOT NULL"
        )
    cutoff_ms = (time.time() - settings.rider_offline_after_seconds) * 1000
    online = await redis_client.client().zcount(Keys.RIDERS_LASTSEEN, cutoff_ms, "+inf")

    def avg(name: str) -> float | None:
        value = timing[name] if timing else None
        return round(float(value), 2) if value is not None else None

    return {
        "orders_by_status": {r["status"]: r["n"] for r in by_status},
        "orders_by_payment_status": {r["payment_status"]: r["n"] for r in by_payment},
        "offers_by_status": {r["status"]: r["n"] for r in offers},
        "avg_seconds": {
            "ready_to_assigned": avg("ready_to_assigned"),
            "assigned_to_delivered": avg("assigned_to_delivered"),
            "placed_to_delivered": avg("placed_to_delivered"),
        },
        "riders_online": int(online),
    }


def _seconds_between(start: Any, end: Any) -> float | None:
    return None if start is None or end is None else round((end - start).total_seconds(), 3)


def _offer_view(offer: Any, decision: dict[str, Any] | None = None) -> dict[str, Any]:
    decision = decision or {}
    return {
        "offer_id": str(offer["id"]),
        "order_id": str(offer["order_id"]),
        "attempt": offer["attempt"],
        "rider_id": str(offer["rider_id"]),
        "status": offer["status"],
        "distance_km": None if offer["distance_km"] is None else round(offer["distance_km"], 3),
        "score": None if offer["score"] is None else round(offer["score"], 3),
        "batched_with": str(offer["batched_with"]) if offer["batched_with"] else None,
        "surge_factor": offer["surge_factor"],
        "radius_km": decision.get("radius_km"),
        "created_at": iso(offer["created_at"]),
        "expires_at": iso(offer["expires_at"]),
        "responded_at": iso(offer["responded_at"]),
        "seconds_to_response": _seconds_between(offer["created_at"], offer["responded_at"]),
        "candidates": decision.get("candidates", []),
    }


@router.get(
    "/orders/{order_id}/dispatch",
    summary="Dispatch explainer: every rider this order was offered to, why, and what happened",
    responses=error_responses(404),
)
async def order_dispatch(order_id: str, _: Principal = Depends(admin_only)) -> dict[str, Any]:
    if not is_uuid(order_id):
        raise AppError(404, "ORDER_NOT_FOUND", "Order not found")
    async with db.pool().acquire() as conn:
        order = await conn.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
        if order is None:
            raise AppError(404, "ORDER_NOT_FOUND", "Order not found")
        offers = await conn.fetch("SELECT * FROM dispatch_offers WHERE order_id = $1 ORDER BY created_at", order_id)
        offered_events = await conn.fetch("SELECT data FROM order_events WHERE order_id = $1 AND type = 'OFFERED' ORDER BY id", order_id)
        no_rider = await conn.fetchval("SELECT count(*) FROM order_events WHERE order_id = $1 AND type = 'DISPATCH_NO_RIDER'", order_id)
    decisions = {e["data"].get("offer_id"): e["data"] for e in offered_events}
    return {
        "order_id": str(order["id"]),
        "status": order["status"],
        "rider_id": str(order["rider_id"]) if order["rider_id"] else None,
        "batched_with": str(order["batched_with"]) if order["batched_with"] else None,
        "dispatch_attempts": order["dispatch_attempts"],
        "no_rider_rounds_logged": no_rider,
        "ready_at": iso(order["ready_at"]),
        "assigned_at": iso(order["assigned_at"]),
        "seconds_ready_to_assigned": _seconds_between(order["ready_at"], order["assigned_at"]),
        "offer_timeout_seconds": settings.offer_timeout_seconds,
        "offers": [_offer_view(o, decisions.get(str(o["id"]))) for o in offers],
    }


@router.get("/dispatches", summary="Live feed of the latest dispatch offers across the city and how they ended")
async def recent_dispatches(limit: int = Query(25, ge=1, le=200), _: Principal = Depends(admin_only)) -> dict[str, Any]:
    rows = await db.pool().fetch("SELECT * FROM dispatch_offers ORDER BY created_at DESC LIMIT $1", limit)
    return {"offers": [_offer_view(r) for r in rows]}


@router.get("/config", summary="Live dispatch, batching, surge and rate-limit settings (as configured on this deployment)")
async def ops_config(_: Principal = Depends(admin_only)) -> dict[str, Any]:
    return {
        "dispatch": {
            "offer_timeout_seconds": settings.offer_timeout_seconds,
            "radius_km": settings.dispatch_radius_km,
            "max_radius_km": settings.dispatch_max_radius_km,
            "rider_offline_after_seconds": settings.rider_offline_after_seconds,
            "default_rider_capacity": settings.default_rider_capacity,
        },
        "batching": {
            "enabled": settings.batching_enabled,
            "max_pickup_gap_km": settings.batch_max_pickup_gap_km,
            "max_detour_km": settings.batch_max_detour_km,
            "bonus_km": settings.batch_bonus_km,
        },
        "surge": {"enabled": settings.surge_enabled, "threshold": settings.surge_threshold},
        "rate_limits_per_minute": {
            "enabled": settings.rate_limit_enabled,
            "api": settings.rate_limit_per_minute,
            "location_pings": settings.location_rate_limit_per_minute,
            "auth": settings.auth_rate_limit_per_minute,
        },
        "eta_model": {"rider_speed_kmph": settings.rider_speed_kmph, "road_factor": settings.road_factor},
        "ai_support_provider": settings.llm_provider,
    }


@router.post(
    "/reset",
    summary="Clear all orders, offers, webhook/idempotency records and eval actors (requires EVAL_ENABLED=true)",
    dependencies=[Depends(require_eval_enabled)],
    responses=error_responses(404),
)
async def reset_simulation(_: Principal = Depends(admin_only)) -> dict[str, Any]:
    """Reset runtime simulation state while keeping admin, demo and registered accounts intact."""
    async with db.pool().acquire() as conn, conn.transaction():
        await conn.execute("DELETE FROM idempotency_keys")
        offers_deleted = await conn.fetchval("SELECT count(*) FROM dispatch_offers")
        orders_deleted = int((await conn.execute("DELETE FROM orders")).split()[-1])
        await conn.execute("DELETE FROM webhook_events")
        actors_deleted = int((await conn.execute("DELETE FROM users WHERE email IS NULL")).split()[-1])
        await conn.execute("UPDATE riders SET slots_used = 0, last_lat = NULL, last_lng = NULL, last_seen_at = NULL")

    r = redis_client.client()
    keys_to_delete = [
        Keys.RIDERS_GEO,
        Keys.RIDERS_LASTSEEN,
        Keys.RIDERS_DIRTY,
        Keys.OFFER_TIMEOUTS,
        Keys.DISPATCH_STREAM,
    ]
    for pattern in ("rider:*:loc", "rider:*:orders", "order:*:track"):
        async for key in r.scan_iter(match=pattern):
            keys_to_delete.append(key)
    if keys_to_delete:
        await r.delete(*keys_to_delete)
    await ensure_group()

    return {
        "ok": True,
        "deleted": {
            "orders": orders_deleted,
            "offers": int(offers_deleted),
            "eval_actors": actors_deleted,
        },
    }
