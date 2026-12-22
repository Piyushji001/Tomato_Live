"""The async dispatch worker. Runs inside the API process (RUN_WORKER=true) or alone (`python -m app.worker`).

Loops (each one logs and survives its own errors):
  consumer        XREADGROUP on the dispatch stream -> dispatch_order() for each job, in parallel
  offer timeouts  every 250 ms: offers whose 30 s window has passed are expired -> next rider
  reconciliation  every 1 s: READY orders with no rider and no pending offer are re-queued
                  (safety net for lost queue messages, backoff after "no rider", crashes)
  offline         every 1 s: riders silent for 60 s leave the GEO index; their pending offers move on
  location flush  every 10 s: latest positions copied from Redis to Postgres in one batch
  redis rebuild   every 30 s: re-derive rider->orders sets and order track hashes from Postgres,
                  so live tracking recovers by itself if Redis is flushed or restarted

Running several workers is safe: the consumer group hands each job to one
worker, ZREM decides which worker expires an offer, and SKIP LOCKED / row locks
make the database work idempotent.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import socket
import time
from collections.abc import Awaitable, Callable
from typing import Any

from redis.exceptions import ResponseError

from app import db, redis_client
from app.dispatch.queue import enqueue_dispatch, ensure_group, schedule_offer_timeout
from app.dispatch.service import dispatch_order, expire_offer, expire_offers_of_riders
from app.redis_client import Keys
from app.riders.location import flush_dirty_locations, mark_silent_riders_offline
from app.tracking.publisher import cache_order

log = logging.getLogger("tomato.dispatch.worker")

READ_COUNT = 32
READ_BLOCK_MS = 1000
CLAIM_IDLE_MS = 30_000
CLAIM_EVERY_S = 30.0
REBUILD_EVERY_S = 30.0
REBUILD_BATCH = 10_000


class DispatchWorker:
    def __init__(self, concurrency: int = 16) -> None:
        self.consumer = f"{socket.gethostname()}-{os.getpid()}-{secrets.token_hex(3)}"
        self._sem = asyncio.Semaphore(concurrency)
        self._tasks: list[asyncio.Task[None]] = []
        self._stopping = asyncio.Event()
        self._last_claim = time.monotonic()

    # --- lifecycle ---------------------------------------------------------------------

    async def start(self) -> None:
        await ensure_group()
        self._stopping.clear()
        loops: list[tuple[str, float, Callable[[], Awaitable[Any]]]] = [
            ("consumer", 0.0, self.consume_once),
            ("offer-timeouts", 0.25, self.expire_due_offers),
            ("offer-timeouts-db", 5.0, self.expire_overdue_offers_from_db),
            ("reconcile", 1.0, self.requeue_waiting_orders),
            ("offline", 1.0, self.detect_offline_riders),
            ("location-flush", 10.0, flush_dirty_locations),
            ("redis-rebuild", REBUILD_EVERY_S, self.rebuild_tracking_state),
        ]
        self._tasks = [asyncio.create_task(self._loop(name, every, fn), name=f"dispatch-{name}") for name, every, fn in loops]
        log.info("dispatch worker %s started", self.consumer)

    async def stop(self) -> None:
        self._stopping.set()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        log.info("dispatch worker %s stopped", self.consumer)

    async def _loop(self, name: str, every: float, fn: Callable[[], Awaitable[Any]]) -> None:
        while not self._stopping.is_set():
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("dispatch loop %s failed; continuing", name)
                await asyncio.sleep(1.0)
            if every:
                await asyncio.sleep(every)

    async def _bounded(self, coro: Awaitable[Any]) -> Any:
        async with self._sem:
            return await coro

    # --- 1. queue consumer -------------------------------------------------------------

    async def consume_once(self) -> None:
        r = redis_client.client()
        try:
            resp = await r.xreadgroup(
                Keys.DISPATCH_GROUP, self.consumer, {Keys.DISPATCH_STREAM: ">"}, count=READ_COUNT, block=READ_BLOCK_MS
            )
        except ResponseError as exc:
            if "NOGROUP" in str(exc):  # stream/group was deleted (e.g. Redis flushed): recreate and carry on
                await ensure_group()
                return
            raise
        for _stream, messages in resp or []:
            await self._handle(messages)
        if time.monotonic() - self._last_claim > CLAIM_EVERY_S:
            self._last_claim = time.monotonic()
            await self.claim_abandoned()

    async def claim_abandoned(self) -> None:
        """Take over jobs a crashed worker read but never acknowledged."""
        resp = await redis_client.client().xautoclaim(
            Keys.DISPATCH_STREAM, Keys.DISPATCH_GROUP, self.consumer, min_idle_time=CLAIM_IDLE_MS, start_id="0-0", count=100
        )
        messages = resp[1] if resp and len(resp) > 1 else []
        if messages:
            log.info("reclaimed %d abandoned dispatch jobs", len(messages))
            await self._handle(messages)

    async def _handle(self, messages: list[tuple[str, dict[str, str]]]) -> None:
        msg_ids = [msg_id for msg_id, _ in messages]
        order_ids = list(dict.fromkeys(f["order_id"] for _, f in messages if f and f.get("order_id")))  # de-duplicated
        results = await asyncio.gather(*(self._bounded(dispatch_order(oid)) for oid in order_ids), return_exceptions=True)
        for oid, res in zip(order_ids, results, strict=False):
            if isinstance(res, BaseException):
                log.error("dispatch of order %s failed: %r (the sweep will retry)", oid, res)
        if msg_ids:
            await redis_client.client().xack(Keys.DISPATCH_STREAM, Keys.DISPATCH_GROUP, *msg_ids)

    # --- 2. offer timeouts -------------------------------------------------------------

    async def expire_due_offers(self) -> None:
        r = redis_client.client()
        due = await r.zrangebyscore(Keys.OFFER_TIMEOUTS, "-inf", time.time() * 1000, start=0, num=200)
        mine = []
        for offer_id in due:
            if await r.zrem(Keys.OFFER_TIMEOUTS, offer_id):  # exactly one worker wins each offer
                mine.append(offer_id)
        if mine:
            await asyncio.gather(*(self._bounded(self._expire(oid)) for oid in mine), return_exceptions=True)

    async def _expire(self, offer_id: str) -> None:
        result = await expire_offer(offer_id)
        if result.status == "not_due" and result.expires_at is not None:
            await schedule_offer_timeout(offer_id, result.expires_at)  # our clock ran slightly ahead of Postgres

    async def expire_overdue_offers_from_db(self) -> None:
        """Fallback if a Redis timeout entry was lost: Postgres is the source of truth for expiry."""
        rows = await db.pool().fetch(
            "SELECT id::text AS id FROM dispatch_offers "
            "WHERE status = 'PENDING' AND expires_at < clock_timestamp() - interval '1 second' LIMIT 200"
        )
        for row in rows:
            await self._bounded(expire_offer(row["id"]))

    # --- 3. reconciliation sweep -------------------------------------------------------

    async def requeue_waiting_orders(self) -> None:
        rows = await db.pool().fetch(
            """
            UPDATE orders SET next_dispatch_at = clock_timestamp() + interval '2 seconds'
            WHERE id IN (
                SELECT o.id FROM orders o
                WHERE o.status = 'READY' AND o.rider_id IS NULL
                  AND (o.next_dispatch_at IS NULL OR o.next_dispatch_at <= clock_timestamp())
                  AND NOT EXISTS (SELECT 1 FROM dispatch_offers d WHERE d.order_id = o.id AND d.status = 'PENDING')
                ORDER BY o.ready_at
                LIMIT 200
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id::text AS id
            """
        )
        for row in rows:
            await enqueue_dispatch(row["id"], "sweep")

    # --- 4. offline riders -------------------------------------------------------------

    async def detect_offline_riders(self) -> None:
        gone = await mark_silent_riders_offline()
        if gone:
            moved = await expire_offers_of_riders(gone)
            log.info("%d riders went offline; %d pending offers moved on", len(gone), moved)

    # --- 6. self-healing of derived Redis state ----------------------------------------

    async def rebuild_tracking_state(self) -> int:
        """Postgres is the source of truth: re-create the Redis state that pings rely on for in-flight orders.

        rider:{id}:orders  -> lets a ping find the orders it must publish to
        order:{id}:track   -> lets a ping compute the ETA without SQL
        Both are idempotent to rewrite. Returns how many track hashes had to be re-created.
        """
        rows = await db.pool().fetch(
            "SELECT * FROM orders WHERE status IN ('READY', 'PICKED_UP') AND rider_id IS NOT NULL LIMIT $1", REBUILD_BATCH
        )
        if not rows:
            return 0
        r = redis_client.client()
        pipe = r.pipeline(transaction=False)
        for row in rows:
            pipe.sadd(Keys.rider_orders(str(row["rider_id"])), str(row["id"]))
        await pipe.execute()

        pipe = r.pipeline(transaction=False)
        for row in rows:
            pipe.exists(Keys.order_track(str(row["id"])))
        present = await pipe.execute()
        missing = [row for row, exists in zip(rows, present, strict=False) if not exists]
        for row in missing:
            await cache_order(row)
        if missing:
            log.warning("re-created tracking state for %d in-flight orders (was Redis flushed?)", len(missing))
        return len(missing)
