"""Riders API: location pings (M3) and dispatch offers (M4)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app import db
from app.common import is_uuid, iso, money
from app.dispatch import service as dispatch
from app.errors import AppError, error_responses
from app.metrics import RIDER_PINGS
from app.ratelimit import location_rate_limit, rate_limit
from app.riders.location import ingest_ping
from app.riders.schemas import AcceptOut, LocationAck, LocationPingIn, OffersOut, RejectOut, RiderOut
from app.security import Principal, ensure_self_or_admin, require_roles
from app.tracking.publisher import rider_location

router = APIRouter(prefix="/api/riders", tags=["riders"], dependencies=[rate_limit("riders")])

rider_or_admin = require_roles("rider", "admin")


async def _authorize(principal: Principal, rider_id: str) -> None:
    """Riders act only on themselves; admins on any existing rider."""
    ensure_self_or_admin(principal, rider_id)
    if principal.is_admin and (not is_uuid(rider_id) or not await db.pool().fetchval("SELECT 1 FROM riders WHERE id = $1", rider_id)):
        raise AppError(404, "RIDER_NOT_FOUND", "Rider not found")


@router.post(
    "/{rider_id}/location",
    response_model=LocationAck,
    summary="Ingest a location ping (riders ping every ~5 s)",
    dependencies=[location_rate_limit()],
    responses=error_responses(401, 403, 404, 422, 429),
)
async def post_location(rider_id: str, body: LocationPingIn, principal: Principal = Depends(rider_or_admin)) -> dict[str, Any]:
    await _authorize(principal, rider_id)
    ack = await ingest_ping(rider_id, body.lat, body.lng, client_ts=body.timestamp, speed_mps=body.speed_mps(), heading=body.heading)
    RIDER_PINGS.labels("stale" if ack.get("stale") else "accepted").inc()
    return ack


@router.get(
    "/{rider_id}/offers",
    response_model=OffersOut,
    summary="Pending dispatch offers for this rider",
    responses=error_responses(401, 403, 404),
)
async def list_offers(rider_id: str, principal: Principal = Depends(rider_or_admin)) -> dict[str, Any]:
    await _authorize(principal, rider_id)
    rows = await db.pool().fetch(
        """
        SELECT d.id::text AS offer_id, d.order_id::text AS order_id, d.status, d.expires_at, d.distance_km,
               d.batched_with::text AS batched_with,
               GREATEST(0, EXTRACT(EPOCH FROM (d.expires_at - clock_timestamp())))::float8 AS expires_in,
               o.pickup_lat, o.pickup_lng, o.dropoff_lat, o.dropoff_lng, o.restaurant_id::text AS restaurant_id, o.total
        FROM dispatch_offers d JOIN orders o ON o.id = d.order_id
        WHERE d.rider_id = $1 AND d.status = 'PENDING' AND d.expires_at > clock_timestamp()
        ORDER BY d.created_at
        """,
        rider_id,
    )
    return {
        "offers": [
            {
                "offer_id": r["offer_id"],
                "order_id": r["order_id"],
                "status": r["status"],
                "expires_at": iso(r["expires_at"]),
                "expires_in_seconds": round(r["expires_in"], 3),
                "distance_km": None if r["distance_km"] is None else round(r["distance_km"], 3),
                "pickup": {"lat": r["pickup_lat"], "lng": r["pickup_lng"]},
                "dropoff": {"lat": r["dropoff_lat"], "lng": r["dropoff_lng"]},
                "restaurant_id": r["restaurant_id"],
                "total": money(r["total"]),
                "batched_with": r["batched_with"],
            }
            for r in rows
        ]
    }


@router.post(
    "/{rider_id}/offers/{offer_id}/accept",
    response_model=AcceptOut,
    summary="Accept an offer (first and only winner gets the order)",
    responses=error_responses(401, 403, 404, 409),
)
async def accept(rider_id: str, offer_id: str, principal: Principal = Depends(rider_or_admin)) -> dict[str, Any]:
    await _authorize(principal, rider_id)
    return await dispatch.accept_offer(rider_id, offer_id)


@router.post(
    "/{rider_id}/offers/{offer_id}/reject",
    response_model=RejectOut,
    summary="Reject an offer (the order moves to the next rider)",
    responses=error_responses(401, 403, 404, 409),
)
async def reject(rider_id: str, offer_id: str, principal: Principal = Depends(rider_or_admin)) -> dict[str, Any]:
    await _authorize(principal, rider_id)
    return await dispatch.reject_offer(rider_id, offer_id)


@router.post(
    "/{rider_id}/offers/{offer_id}/decline",
    response_model=RejectOut,
    summary="Alias of /reject",
    responses=error_responses(401, 403, 404, 409),
)
async def decline(rider_id: str, offer_id: str, principal: Principal = Depends(rider_or_admin)) -> dict[str, Any]:
    await _authorize(principal, rider_id)
    return await dispatch.reject_offer(rider_id, offer_id)


@router.get(
    "/{rider_id}",
    response_model=RiderOut,
    summary="Rider status: online, location, load, active orders",
    responses=error_responses(401, 403, 404),
)
async def get_rider(rider_id: str, principal: Principal = Depends(rider_or_admin)) -> dict[str, Any]:
    await _authorize(principal, rider_id)
    pool = db.pool()
    row = await pool.fetchrow(
        "SELECT id::text AS id, capacity, slots_used, last_lat, last_lng, last_seen_at FROM riders WHERE id = $1", rider_id
    )
    if row is None:
        raise AppError(404, "RIDER_NOT_FOUND", "Rider not found")
    active = await pool.fetch(
        "SELECT id::text AS id, status FROM orders WHERE rider_id = $1 AND status IN ('READY', 'PICKED_UP') ORDER BY assigned_at",
        rider_id,
    )
    pending = await pool.fetchval("SELECT count(*) FROM dispatch_offers WHERE rider_id = $1 AND status = 'PENDING'", rider_id)
    location = await rider_location(rider_id)
    if location is None and row["last_lat"] is not None:  # Redis lost it: fall back to the Postgres snapshot
        location = {
            "id": rider_id,
            "lat": row["last_lat"],
            "lng": row["last_lng"],
            "last_seen_at": iso(row["last_seen_at"]),
            "online": False,
        }
    return {
        "id": row["id"],
        "capacity": row["capacity"],
        "slots_used": row["slots_used"],
        "free_slots": row["capacity"] - row["slots_used"],
        "online": bool(location and location.get("online")),
        "location": location,
        "active_orders": [{"id": a["id"], "status": a["status"]} for a in active],
        "pending_offers": pending,
    }
