"""Redis connection + every key name used in the system (one place, no typos)."""

from __future__ import annotations

import redis.asyncio as aioredis

_client: aioredis.Redis | None = None


async def connect(url: str) -> aioredis.Redis:
    global _client
    _client = aioredis.from_url(
        url,
        decode_responses=True,
        health_check_interval=30,
        socket_keepalive=True,
        max_connections=200,
    )
    await _client.ping()
    return _client


def client() -> aioredis.Redis:
    if _client is None:
        raise RuntimeError("redis client is not initialised")
    return _client


async def close() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


class Keys:
    # --- rider location store (M3) ---
    RIDERS_GEO = "riders:geo"  # GEO set: member=rider_id, position = last ping. Only ONLINE riders live here.
    RIDERS_LASTSEEN = "riders:lastseen"  # ZSET: member=rider_id, score=server time (ms) of last ping
    RIDERS_DIRTY = "riders:dirty"  # SET of rider ids whose last position has not been flushed to Postgres yet

    @staticmethod
    def rider_loc(rider_id: str) -> str:
        """HASH lat, lng, ts (client ms), server_ts (ms), speed (m/s), heading."""
        return f"rider:{rider_id}:loc"

    @staticmethod
    def rider_orders(rider_id: str) -> str:
        """SET of order ids currently assigned to this rider (READY/PICKED_UP). Lets a ping fan out without SQL."""
        return f"rider:{rider_id}:orders"

    # --- dispatch (M4) ---
    DISPATCH_STREAM = "dispatch:jobs"  # Redis Stream = the dispatch queue
    DISPATCH_GROUP = "dispatchers"  # consumer group: each job goes to one worker
    OFFER_TIMEOUTS = "dispatch:offer_timeouts"  # ZSET: member=offer_id, score=expires_at (epoch ms)

    # --- tracking (M5) ---
    @staticmethod
    def order_track(order_id: str) -> str:
        """HASH snapshot of the fields needed to compute ETA without touching Postgres."""
        return f"order:{order_id}:track"

    @staticmethod
    def track_channel(order_id: str) -> str:
        """Pub/Sub channel for one order's live events."""
        return f"track:{order_id}"

    TRACK_PATTERN = "track:*"

    # --- rate limiting (bonus) ---
    @staticmethod
    def rate_limit(bucket: str, subject: str, window: int) -> str:
        return f"rl:{bucket}:{subject}:{window}"
