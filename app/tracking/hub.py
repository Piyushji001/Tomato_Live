"""In-process fan-out of tracking events (the realtime gateway's engine).

Why one subscription per process instead of one per SSE client?
A Redis pub/sub subscription holds a dedicated TCP connection. With 10k
customers watching their orders, "one SUBSCRIBE per browser" would mean 10k
Redis connections. Instead every API process opens ONE connection, does
`PSUBSCRIBE track:*`, and a single reader task routes each message to the
local asyncio.Queues of the SSE clients connected to *this* process for that
order. Messages for orders nobody here is watching are simply dropped.

Any process can publish (API handlers, dispatch worker); every gateway
process receives and forwards - so the API and worker can scale separately.

Slow clients cannot block the reader: each queue is bounded, and when it is
full we drop the OLDEST event (the next location/ETA update supersedes it).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from app import redis_client
from app.redis_client import Keys

log = logging.getLogger("tomato.tracking.hub")

QUEUE_MAXSIZE = 256
_CHANNEL_PREFIX = "track:"


class TrackingHub:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()
        self.connected = asyncio.Event()  # set while the pubsub connection is live (tests wait on it)

    # -- lifecycle --------------------------------------------------------------

    async def start(self) -> None:
        self._stopping.clear()
        self._task = asyncio.create_task(self._run(), name="tracking-hub-reader")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    # -- local subscriptions --------------------------------------------------------

    def subscribe(self, order_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
        self._subscribers.setdefault(str(order_id), set()).add(queue)
        return queue

    def unsubscribe(self, order_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        queues = self._subscribers.get(str(order_id))
        if not queues:
            return
        queues.discard(queue)
        if not queues:
            self._subscribers.pop(str(order_id), None)

    def subscriber_count(self, order_id: str | None = None) -> int:
        if order_id is None:
            return sum(len(q) for q in self._subscribers.values())
        return len(self._subscribers.get(str(order_id), ()))

    def dispatch(self, channel: str, raw: str) -> int:
        """Route one pub/sub message to local queues. Returns how many queues received it."""
        if not channel.startswith(_CHANNEL_PREFIX):
            return 0
        queues = self._subscribers.get(channel[len(_CHANNEL_PREFIX) :])
        if not queues:
            return 0
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            log.warning("dropping malformed tracking message on %s", channel)
            return 0
        for queue in list(queues):
            if queue.full():
                try:
                    queue.get_nowait()  # drop the oldest; newer events supersede it
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(payload)
        return len(queues)

    # -- reader loop --------------------------------------------------------------------

    async def _run(self) -> None:
        backoff = 0.5
        while not self._stopping.is_set():
            pubsub = None
            try:
                pubsub = redis_client.client().pubsub(ignore_subscribe_messages=True)
                await pubsub.psubscribe(Keys.TRACK_PATTERN)
                self.connected.set()
                backoff = 0.5
                while not self._stopping.is_set():
                    message = await pubsub.get_message(timeout=1.0)
                    if message is None:
                        continue
                    if message.get("type") == "pmessage":
                        self.dispatch(str(message["channel"]), message["data"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.connected.clear()
                log.warning("tracking pubsub connection lost (%s); reconnecting in %.1fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 10.0)
            finally:
                self.connected.clear()
                if pubsub is not None:
                    try:
                        await pubsub.aclose()
                    except Exception:  # noqa: BLE001
                        pass
