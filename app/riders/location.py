"""Rider location store (M3): Redis GEO for the hot path, Postgres snapshot for durability.

Why this scales: the location write itself is ONE atomic Lua script call (one
Redis round trip) and zero Postgres writes. The request additionally makes one
pipelined round trip for the rate-limit counter, and - only if the rider is
carrying orders - one pipelined read + publish for live tracking. At 5,000
riders pinging every 5 s that is ~1,000 pings/s, a few thousand small Redis
ops/s, which a single Redis handles comfortably. Postgres only receives a
batched snapshot of the latest positions every ~10 s (one executemany).

Data written per ping (see app/redis_client.Keys):
  riders:geo          GEOADD   -> GEOSEARCH finds nearest riders for dispatch
  riders:lastseen     ZADD     -> score = server time; offline detection is a range query
  rider:{id}:loc      HSET     -> lat/lng/ts/speed/heading for tracking + ETA
  riders:dirty        SADD     -> which riders need their snapshot flushed to Postgres
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

from app import db, redis_client
from app.common import from_epoch_ms
from app.config import settings
from app.redis_client import Keys
from app.tracking.publisher import format_rider_location, publish_rider_location

log = logging.getLogger("tomato.riders.location")

LOC_TTL_SECONDS = 24 * 3600

# KEYS: 1 riders:geo, 2 riders:lastseen, 3 rider:{id}:loc, 4 rider:{id}:orders, 5 riders:dirty
# ARGV: 1 rider_id, 2 lng, 3 lat, 4 client_ts_ms, 5 server_ts_ms, 6 speed_mps|'', 7 heading|'', 8 ttl
# Returns {code, active_order_ids}: code 0 = stale (ignored), 1 = stored, 2 = stored and rider just came online.
_INGEST_LUA = """
local prev = redis.call('HGET', KEYS[3], 'ts')
if prev and tonumber(prev) and tonumber(prev) > tonumber(ARGV[4]) then
  -- Out-of-order (older) reading: keep the newer position, but the device is alive,
  -- so refresh liveness for an already-online rider (XX = never resurrect an offline one).
  redis.call('ZADD', KEYS[2], 'XX', ARGV[5], ARGV[1])
  return {0, redis.call('SMEMBERS', KEYS[4])}
end
redis.call('GEOADD', KEYS[1], ARGV[2], ARGV[3], ARGV[1])
local added = redis.call('ZADD', KEYS[2], ARGV[5], ARGV[1])
redis.call('HSET', KEYS[3], 'lat', ARGV[3], 'lng', ARGV[2], 'ts', ARGV[4], 'server_ts', ARGV[5], 'speed', ARGV[6], 'heading', ARGV[7])
redis.call('EXPIRE', KEYS[3], tonumber(ARGV[8]))
redis.call('SADD', KEYS[5], ARGV[1])
return {1 + added, redis.call('SMEMBERS', KEYS[4])}
"""

# KEYS: 1 riders:lastseen, 2 riders:geo   ARGV: 1 cutoff_ms, 2 limit
# Atomically removes riders whose last ping is older than the cutoff. Because it
# runs inside Redis, a ping cannot slip in between "read stale ids" and "remove them".
_OFFLINE_LUA = """
local ids = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, tonumber(ARGV[2]))
for _, id in ipairs(ids) do
  redis.call('ZREM', KEYS[1], id)
  redis.call('ZREM', KEYS[2], id)
end
return ids
"""


_script_cache: dict[tuple[int, str], Any] = {}


def _script(source: str) -> Any:
    """Register a Lua script once per Redis client (redis-py then uses EVALSHA)."""
    r = redis_client.client()
    key = (id(r), source)
    if key not in _script_cache:
        _script_cache[key] = r.register_script(source)
    return _script_cache[key]


def parse_client_ts(value: float | str | None, now_ms: int) -> int:
    """Client fix time -> epoch ms. Accepts epoch seconds, epoch ms or ISO-8601; future values are clamped to now."""
    ts_ms: float | None = None
    if isinstance(value, int | float):
        ts_ms = float(value)
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            ts_ms = float(text)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                ts_ms = parsed.timestamp() * 1000
            except ValueError:
                ts_ms = None
    if ts_ms is None or ts_ms <= 0:
        return now_ms
    if ts_ms < 1e11:  # looks like seconds, not milliseconds
        ts_ms *= 1000
    return int(min(ts_ms, now_ms))


async def ingest_ping(
    rider_id: str,
    lat: float,
    lng: float,
    *,
    client_ts: float | str | None = None,
    speed_mps: float | None = None,
    heading: float | None = None,
) -> dict[str, Any]:
    """Store one ping atomically and fan the new position out to the rider's active orders."""
    server_ms = int(time.time() * 1000)
    client_ms = parse_client_ts(client_ts, server_ms)
    speed_s = "" if speed_mps is None else f"{speed_mps:.3f}"
    heading_s = "" if heading is None else f"{heading:.1f}"

    code, active = await _script(_INGEST_LUA)(
        keys=[Keys.RIDERS_GEO, Keys.RIDERS_LASTSEEN, Keys.rider_loc(rider_id), Keys.rider_orders(rider_id), Keys.RIDERS_DIRTY],
        args=[rider_id, lng, lat, client_ms, server_ms, speed_s, heading_s, LOC_TTL_SECONDS],
    )
    code = int(code)
    active_ids = sorted(str(a) for a in (active or []))

    if code > 0 and active_ids:
        rider = format_rider_location(
            rider_id,
            {"lat": str(lat), "lng": str(lng), "ts": str(client_ms), "server_ts": str(server_ms), "speed": speed_s, "heading": heading_s},
            server_ms,
        )
        if rider is not None:
            await publish_rider_location(rider_id, rider, active_ids)
    if code == 2:
        log.info("rider %s came online", rider_id)

    return {
        "accepted": code > 0,
        "stale": code == 0,
        "rider_id": rider_id,
        "online": True,
        "became_online": code == 2,
        "active_orders": active_ids,
    }


async def mark_silent_riders_offline(limit: int = 500) -> list[str]:
    """Remove riders silent for RIDER_OFFLINE_AFTER_SECONDS from the GEO index. Returns their ids."""
    cutoff_ms = int(time.time() * 1000) - settings.rider_offline_after_seconds * 1000
    ids = await _script(_OFFLINE_LUA)(keys=[Keys.RIDERS_LASTSEEN, Keys.RIDERS_GEO], args=[cutoff_ms, limit])
    return [str(i) for i in (ids or [])]


async def online_rider_ids(rider_ids: list[str]) -> set[str]:
    """Subset of rider_ids whose last ping is inside the online window."""
    if not rider_ids:
        return set()
    scores = await redis_client.client().zmscore(Keys.RIDERS_LASTSEEN, rider_ids)
    cutoff_ms = time.time() * 1000 - settings.rider_offline_after_seconds * 1000
    return {rid for rid, score in zip(rider_ids, scores, strict=False) if score is not None and float(score) >= cutoff_ms}


async def flush_dirty_locations(batch: int = 1000) -> int:
    """Copy the latest Redis positions of recently-moved riders into Postgres in one batched UPDATE."""
    r = redis_client.client()
    ids = await r.spop(Keys.RIDERS_DIRTY, batch)
    if not ids:
        return 0
    pipe = r.pipeline(transaction=False)
    for rid in ids:
        pipe.hmget(Keys.rider_loc(rid), "lat", "lng", "server_ts")
    values = await pipe.execute()
    rows = []
    for rid, (lat, lng, server_ts) in zip(ids, values, strict=False):
        if lat and lng and server_ts:
            rows.append((float(lat), float(lng), from_epoch_ms(server_ts), rid))
    if rows:
        await db.pool().executemany("UPDATE riders SET last_lat = $1, last_lng = $2, last_seen_at = $3 WHERE id = $4::uuid", rows)
    return len(rows)
