"""Realtime tracking gateway (M5): Server-Sent Events per order.

    GET /api/orders/{order_id}/track   (Authorization: Bearer <jwt>  or  ?token=<jwt>)

Every event is an UNNAMED SSE message (no `event:` line), so browser
`EventSource.onmessage` and generic SSE clients receive all of them. The kind
of event is the `type` field inside the JSON:
    retry: 3000
    id: 1 / data: {"type":"snapshot", ...current status, rider, location, eta...}
    id: 2 / data: {"type":"status", "event":"RIDER_ASSIGNED", ...}   on every order change
    id: 3 / data: {"type":"location", ...}   on every rider ping (~5 s) once a rider is assigned, fresh ETA
    : keep-alive                              comment every 15 s so proxies keep the connection open
The stream ends after the DELIVERED/CANCELLED status event. On reconnect the
client gets a fresh snapshot, so nothing is lost by missing events while offline.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app import db
from app.errors import error_responses
from app.metrics import SSE_CONNECTIONS
from app.orders.service import get_order_for_principal
from app.ratelimit import rate_limit
from app.security import Principal, get_principal, get_principal_sse
from app.tracking import publisher
from app.tracking.hub import TrackingHub
from app.tracking.publisher import TERMINAL_STATUSES

router = APIRouter(tags=["tracking"], dependencies=[rate_limit("tracking")])

HEARTBEAT_SECONDS = 15.0
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}

_EXAMPLE_STREAM = """retry: 3000

id: 1
data: {"type":"snapshot","order_id":"3f0c...","status":"READY","rider":null,"location":null,"eta":{"seconds":1260,"minutes":21.0,"at":"2026-12-21T13:42:00Z","stage":"finding_rider","distance_km":null},"ts":"2026-12-21T13:21:00Z"}

id: 2
data: {"type":"status","event":"RIDER_ASSIGNED","order_id":"3f0c...","status":"READY","rider":{"id":"9a1e...","lat":12.97,"lng":77.59,"heading":null,"speed_kmph":null,"last_seen_at":"2026-12-21T13:21:04Z","online":true},"location":{"lat":12.97,"lng":77.59},"eta":{"seconds":980,"minutes":16.3,"at":"2026-12-21T13:37:24Z","stage":"rider_to_restaurant","distance_km":1.42},"ts":"2026-12-21T13:21:04Z"}

id: 3
data: {"type":"location","order_id":"3f0c...","status":"READY","rider":{"id":"9a1e...","lat":12.971,"lng":77.592,"online":true},"location":{"lat":12.971,"lng":77.592},"eta":{"seconds":940,"stage":"rider_to_restaurant","distance_km":1.21},"ts":"2026-12-21T13:21:09Z"}

: keep-alive
"""


def sse_message(data: dict[str, Any], event_id: int) -> str:
    """One unnamed SSE message (the event kind travels in data["type"])."""
    return f"id: {event_id}\ndata: {json.dumps(data, default=str, separators=(',', ':'))}\n\n"


async def _event_stream(
    request: Request, hub: TrackingHub, order_id: str, queue: asyncio.Queue[dict[str, Any]], first: dict[str, Any]
) -> AsyncIterator[str]:
    seq = 1
    SSE_CONNECTIONS.inc()
    try:
        yield "retry: 3000\n\n"
        yield sse_message(first, seq)
        if first["status"] in TERMINAL_STATUSES:
            return
        while True:
            try:
                payload = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
            except TimeoutError:
                if await request.is_disconnected():
                    return
                yield ": keep-alive\n\n"
                continue
            seq += 1
            yield sse_message(payload, seq)
            if payload.get("type") == "status" and payload.get("status") in TERMINAL_STATUSES:
                return
    finally:
        SSE_CONNECTIONS.dec()
        hub.unsubscribe(order_id, queue)


@router.get(
    "/api/orders/{order_id}/track",
    summary="Live tracking stream (Server-Sent Events)",
    description=(
        "Subscribe to one order's live updates. Auth with `Authorization: Bearer <jwt>` or `?token=<jwt>` "
        "(browsers' EventSource cannot set headers). Allowed: the order's customer, its restaurant, the assigned rider, admins.\n\n"
        "Events are unnamed SSE messages (no `event:` line, so `EventSource.onmessage` receives them all); each `data:` is JSON "
        "with `type, order_id, status, rider, location{lat,lng}, eta{seconds,minutes,at,stage,distance_km}, ts`. `type` is:\n"
        "* `snapshot` - sent first: the current state.\n"
        "* `status` - every order change; `event` says what happened (STATUS_CHANGED, PAYMENT_SUCCEEDED, RIDER_ASSIGNED, ...).\n"
        "* `location` - every rider ping (~5 s) once a rider is assigned, with a recomputed ETA.\n"
        "* `: keep-alive` comments every 15 s.\n\n"
        "The stream closes after the DELIVERED or CANCELLED status event (or right after the snapshot if already finished)."
    ),
    response_class=StreamingResponse,
    responses={
        200: {"description": "text/event-stream", "content": {"text/event-stream": {"example": _EXAMPLE_STREAM}}},
        **error_responses(401, 403, 404, 429),
    },
)
async def track_order(order_id: str, request: Request, principal: Principal = Depends(get_principal_sse)) -> StreamingResponse:
    order = await get_order_for_principal(principal, order_id)
    hub: TrackingHub = request.app.state.tracking_hub
    oid = str(order["id"])
    # Subscribe BEFORE reading the state for the snapshot, so no event can slip in between.
    queue = hub.subscribe(oid)
    try:
        fresh = await db.pool().fetchrow("SELECT * FROM orders WHERE id = $1", oid)
        first = await publisher.snapshot(fresh or order)
    except BaseException:
        hub.unsubscribe(oid, queue)
        raise
    return StreamingResponse(_event_stream(request, hub, oid, queue, first), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get(
    "/api/orders/{order_id}/eta",
    summary="Current ETA and rider position (polling fallback for clients without SSE)",
    responses=error_responses(401, 403, 404, 429),
)
async def order_eta(order_id: str, principal: Principal = Depends(get_principal)) -> dict[str, Any]:
    order = await get_order_for_principal(principal, order_id)
    snap = await publisher.snapshot(order)
    return {
        "order_id": snap["order_id"],
        "status": snap["status"],
        "eta": snap["eta"],
        "rider": snap["rider"],
        "location": snap["location"],
        "ts": snap["ts"],
    }
