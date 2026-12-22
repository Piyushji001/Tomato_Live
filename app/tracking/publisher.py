"""Realtime event contract + publishing helpers (shared by every module).

Every tracking event is JSON published on Redis channel `track:{order_id}` and
forwarded verbatim by the SSE gateway. Shape:

    {
      "type": "snapshot" | "status" | "location",
      "order_id": "...",
      "status": "PLACED" | ... ,
      "event": "RIDER_ASSIGNED" | "STATUS_CHANGED" | ...   (status events only)
      "rider": {"id","lat","lng","heading","speed_kmph","last_seen_at","online"} | null,
      "location": {"lat","lng"} | null,        (the rider's position; null until a rider is assigned)
      "eta": {"seconds","minutes","at","stage","distance_km"},
      "ts": "2026-12-21T10:00:00Z"
    }

Rule: publish only AFTER the Postgres transaction has committed, and never let
a Redis hiccup fail the request (Postgres is the source of truth; the SSE
gateway always sends a fresh snapshot on connect).
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from app import redis_client
from app.common import epoch_ms, from_epoch_ms, iso, utcnow
from app.config import settings
from app.redis_client import Keys
from app.tracking.eta import Eta, estimate_eta

log = logging.getLogger("tomato.tracking")

TERMINAL_STATUSES = {"DELIVERED", "CANCELLED"}
TRACK_TTL_SECONDS = 2 * 24 * 3600


def _s(value: Any) -> str:
    """Serialise for a Redis hash field ('' means None)."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return str(epoch_ms(value))
    return str(value)


def track_fields(order: Mapping[str, Any]) -> dict[str, str]:
    """The subset of an order row needed to compute ETA from a rider ping without SQL."""
    return {
        "status": _s(order["status"]),
        "customer_id": _s(order["customer_id"]),
        "restaurant_id": _s(order["restaurant_id"]),
        "rider_id": _s(order.get("rider_id")),
        "pickup_lat": _s(order["pickup_lat"]),
        "pickup_lng": _s(order["pickup_lng"]),
        "dropoff_lat": _s(order["dropoff_lat"]),
        "dropoff_lng": _s(order["dropoff_lng"]),
        "prep_minutes": _s(order.get("prep_minutes") or settings.default_prep_minutes),
        "created_at": _s(order.get("created_at")),
        "accepted_at": _s(order.get("accepted_at")),
        "ready_at": _s(order.get("ready_at")),
        "picked_up_at": _s(order.get("picked_up_at")),
    }


async def cache_order(order: Mapping[str, Any]) -> dict[str, str]:
    fields = track_fields(order)
    key = Keys.order_track(str(order["id"]))
    pipe = redis_client.client().pipeline(transaction=True)
    pipe.hset(key, mapping=fields)
    pipe.expire(key, TRACK_TTL_SECONDS)
    await pipe.execute()
    return fields


async def rider_location(rider_id: str | None) -> dict[str, Any] | None:
    """Last known rider position from Redis, plus whether the rider is online (pinged within the window)."""
    if not rider_id:
        return None
    r = redis_client.client()
    pipe = r.pipeline(transaction=False)
    pipe.hgetall(Keys.rider_loc(str(rider_id)))
    pipe.zscore(Keys.RIDERS_LASTSEEN, str(rider_id))
    loc, last_seen_ms = await pipe.execute()
    return format_rider_location(str(rider_id), loc, last_seen_ms)


def format_rider_location(rider_id: str, loc: Mapping[str, str] | None, last_seen_ms: float | None) -> dict[str, Any] | None:
    if not loc or not loc.get("lat"):
        return None
    now_ms = time.time() * 1000
    online = last_seen_ms is not None and (now_ms - float(last_seen_ms)) <= settings.rider_offline_after_seconds * 1000
    speed_mps = float(loc["speed"]) if loc.get("speed") not in (None, "") else None
    return {
        "id": rider_id,
        "lat": float(loc["lat"]),
        "lng": float(loc["lng"]),
        "heading": float(loc["heading"]) if loc.get("heading") not in (None, "") else None,
        "speed_kmph": round(speed_mps * 3.6, 1) if speed_mps is not None else None,
        "last_seen_at": iso(from_epoch_ms(loc.get("server_ts") or loc.get("ts"))),
        "online": online,
    }


def eta_from_track(track: Mapping[str, str], rider: Mapping[str, Any] | None, now: datetime | None = None) -> Eta:
    now = now or utcnow()
    rider_pos = (float(rider["lat"]), float(rider["lng"])) if rider else None
    return estimate_eta(
        status=track["status"],
        now=now,
        pickup=(float(track["pickup_lat"]), float(track["pickup_lng"])),
        dropoff=(float(track["dropoff_lat"]), float(track["dropoff_lng"])),
        rider_pos=rider_pos,
        has_rider=bool(track.get("rider_id")),
        accepted_at=from_epoch_ms(track.get("accepted_at")),
        picked_up_at=from_epoch_ms(track.get("picked_up_at")),
        prep_minutes=float(track.get("prep_minutes") or settings.default_prep_minutes),
        speed_kmph=settings.rider_speed_kmph,
        road_factor=settings.road_factor,
    )


def build_payload(
    event_type: str,
    order_id: str,
    track: Mapping[str, str],
    rider: Mapping[str, Any] | None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    now = utcnow()
    payload: dict[str, Any] = {
        "type": event_type,
        "order_id": order_id,
        "status": track["status"],
        "rider": dict(rider) if rider else None,
        "location": {"lat": rider["lat"], "lng": rider["lng"]} if rider else None,  # rider position shortcut for clients
        "eta": eta_from_track(track, rider, now).to_dict(),
        "ts": iso(now),
    }
    if extra:
        payload.update(extra)
    return payload


async def snapshot(order: Mapping[str, Any]) -> dict[str, Any]:
    """Current tracking view of an order (used by SSE on connect and by GET /api/orders/{id})."""
    track = track_fields(order)
    rider = await rider_location(track["rider_id"] or None)
    return build_payload("snapshot", str(order["id"]), track, rider)


async def publish(order_id: str, payload: Mapping[str, Any]) -> None:
    await redis_client.client().publish(Keys.track_channel(order_id), json.dumps(payload, default=str))


async def publish_order_status(order: Mapping[str, Any], event: str, extra: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Call after commit whenever an order changes. Refreshes the track cache and pushes a `status` event. Never raises."""
    try:
        track = await cache_order(order)
        rider = await rider_location(track["rider_id"] or None)
        payload = build_payload("status", str(order["id"]), track, rider, {"event": event, **(extra or {})})
        await publish(str(order["id"]), payload)
        return payload
    except Exception:  # noqa: BLE001
        log.warning("failed to publish status event for order %s", order.get("id"), exc_info=True)
        return None


async def publish_rider_location(rider_id: str, rider: Mapping[str, Any], order_ids: list[str]) -> int:
    """Called by the location ingestion path for each ping of a rider with active orders.

    `rider` is the dict from format_rider_location(). Reads each order's cached
    track hash (no SQL), computes a fresh ETA and publishes a `location` event.
    Returns the number of events published. Never raises.
    """
    if not order_ids:
        return 0
    try:
        r = redis_client.client()
        pipe = r.pipeline(transaction=False)
        for oid in order_ids:
            pipe.hgetall(Keys.order_track(oid))
        tracks = await pipe.execute()
        pipe = r.pipeline(transaction=False)
        published = 0
        for oid, track in zip(order_ids, tracks, strict=False):
            if not track or track.get("status") in TERMINAL_STATUSES or track.get("rider_id") != str(rider_id):
                continue
            payload = build_payload("location", oid, track, rider)
            pipe.publish(Keys.track_channel(oid), json.dumps(payload, default=str))
            published += 1
        if published:
            await pipe.execute()
        return published
    except Exception:  # noqa: BLE001
        log.warning("failed to publish location for rider %s", rider_id, exc_info=True)
        return 0


async def add_rider_order(rider_id: str, order_id: str) -> None:
    try:
        await redis_client.client().sadd(Keys.rider_orders(str(rider_id)), str(order_id))
    except Exception:  # noqa: BLE001
        log.warning("failed to add order %s to rider %s set", order_id, rider_id, exc_info=True)


async def remove_rider_order(rider_id: str | None, order_id: str) -> None:
    if not rider_id:
        return
    try:
        await redis_client.client().srem(Keys.rider_orders(str(rider_id)), str(order_id))
    except Exception:  # noqa: BLE001
        log.warning("failed to remove order %s from rider %s set", order_id, rider_id, exc_info=True)
