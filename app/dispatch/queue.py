"""Dispatch queue (Redis Stream) and offer-timeout schedule (Redis ZSET).

HTTP handlers only ever *enqueue*; the dispatch worker does the matching.
Enqueue failures are logged and swallowed: the worker's reconciliation sweep
finds READY-but-unassigned orders in Postgres and re-enqueues them, so a lost
message delays an order by a couple of seconds but never strands it.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

from redis.exceptions import ResponseError

from app import redis_client
from app.common import epoch_ms
from app.redis_client import Keys

log = logging.getLogger("tomato.dispatch.queue")

STREAM_MAXLEN = 100_000


async def ensure_group() -> None:
    """Create the consumer group (and stream) if missing. Safe to call from every process."""
    try:
        await redis_client.client().xgroup_create(Keys.DISPATCH_STREAM, Keys.DISPATCH_GROUP, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def enqueue_dispatch(order_id: str, reason: str) -> bool:
    try:
        await redis_client.client().xadd(
            Keys.DISPATCH_STREAM,
            {"order_id": str(order_id), "reason": reason, "enqueued_at": str(int(time.time() * 1000))},
            maxlen=STREAM_MAXLEN,
            approximate=True,
        )
        return True
    except Exception:  # noqa: BLE001
        log.warning("failed to enqueue dispatch for order %s (sweeper will retry)", order_id, exc_info=True)
        return False


async def schedule_offer_timeout(offer_id: str, expires_at: datetime) -> None:
    try:
        await redis_client.client().zadd(Keys.OFFER_TIMEOUTS, {str(offer_id): epoch_ms(expires_at)})
    except Exception:  # noqa: BLE001
        log.warning("failed to schedule timeout for offer %s (DB sweep will expire it)", offer_id, exc_info=True)


async def clear_offer_timeouts(*offer_ids: str) -> None:
    ids = [str(o) for o in offer_ids if o]
    if not ids:
        return
    try:
        await redis_client.client().zrem(Keys.OFFER_TIMEOUTS, *ids)
    except Exception:  # noqa: BLE001
        log.warning("failed to clear offer timeouts %s", ids, exc_info=True)
