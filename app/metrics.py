"""Prometheus metrics (GET /metrics).

Two kinds:
  * event counters/histograms, incremented where things happen (orders, dispatch, offers, pings, webhooks);
  * state gauges (orders by status, riders online, queue depth) refreshed from Postgres/Redis at scrape time,
    so they are correct even with several API replicas.

Set METRICS_TOKEN to require `Authorization: Bearer <token>` on /metrics.
"""

from __future__ import annotations

import hmac
import logging
import time

from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import db, redis_client
from app.config import settings
from app.errors import unauthorized
from app.redis_client import Keys

log = logging.getLogger("tomato.metrics")

REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS = Counter(
    "tomato_http_requests_total", "HTTP requests by route template and status", ["method", "route", "status"], registry=REGISTRY
)
HTTP_LATENCY = Histogram(
    "tomato_http_request_duration_seconds",
    "HTTP request latency (streaming endpoints excluded)",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
    registry=REGISTRY,
)
ORDERS_CREATED = Counter("tomato_orders_created_total", "Orders created (idempotent replays excluded)", registry=REGISTRY)
ORDER_TRANSITIONS = Counter("tomato_order_transitions_total", "Order status changes", ["to_status"], registry=REGISTRY)
DISPATCH_ATTEMPTS = Counter("tomato_dispatch_attempts_total", "Dispatch attempts by outcome", ["outcome"], registry=REGISTRY)
OFFER_OUTCOMES = Counter("tomato_offer_outcomes_total", "Offers resolved, by outcome", ["outcome"], registry=REGISTRY)
READY_TO_ASSIGNED = Histogram(
    "tomato_ready_to_assigned_seconds",
    "Time from READY to a rider accepting",
    buckets=(0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300),
    registry=REGISTRY,
)
RIDER_PINGS = Counter("tomato_rider_pings_total", "Rider location pings", ["result"], registry=REGISTRY)
PAYMENT_WEBHOOKS = Counter("tomato_payment_webhooks_total", "Payment webhooks by outcome", ["outcome"], registry=REGISTRY)
SSE_CONNECTIONS = Gauge("tomato_sse_connections", "Open live-tracking (SSE) connections on this instance", registry=REGISTRY)
SUPPORT_ANSWERS = Counter("tomato_support_answers_total", "AI support answers", ["provider", "guardrail"], registry=REGISTRY)

ORDERS_BY_STATUS = Gauge("tomato_orders", "Orders by status", ["status"], registry=REGISTRY)
RIDERS_ONLINE = Gauge("tomato_riders_online", "Riders that pinged within the offline window", registry=REGISTRY)
OFFERS_PENDING = Gauge("tomato_offers_pending", "Offers waiting for a rider's answer", registry=REGISTRY)
ORDERS_WAITING_FOR_RIDER = Gauge("tomato_orders_waiting_for_rider", "READY orders with no rider yet", registry=REGISTRY)
DISPATCH_QUEUE_LENGTH = Gauge("tomato_dispatch_queue_length", "Entries in the dispatch stream", registry=REGISTRY)

_KNOWN_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
_PLAIN_ROUTES = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}  # Starlette routes that set no scope["route"]


def _route_label(scope: Scope) -> str:
    """Route *template* (bounded label cardinality), never the raw path."""
    route = getattr(scope.get("route"), "path", None)
    if route:
        return route
    path = scope["path"]
    if path in _PLAIN_ROUTES:
        return path
    return "/assets" if path.startswith("/assets/") else "unmatched"


_STATUSES = ("PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED")
_STREAMING_SUFFIXES = ("/track",)


async def _refresh_state_gauges() -> None:
    try:
        async with db.pool().acquire() as conn:
            rows = await conn.fetch("SELECT status, count(*) AS n FROM orders GROUP BY status")
            counts = {r["status"]: r["n"] for r in rows}
            OFFERS_PENDING.set(await conn.fetchval("SELECT count(*) FROM dispatch_offers WHERE status = 'PENDING'"))
            ORDERS_WAITING_FOR_RIDER.set(await conn.fetchval("SELECT count(*) FROM orders WHERE status = 'READY' AND rider_id IS NULL"))
        for status in _STATUSES:
            ORDERS_BY_STATUS.labels(status).set(counts.get(status, 0))
        r = redis_client.client()
        cutoff_ms = (time.time() - settings.rider_offline_after_seconds) * 1000
        RIDERS_ONLINE.set(await r.zcount(Keys.RIDERS_LASTSEEN, cutoff_ms, "+inf"))
        DISPATCH_QUEUE_LENGTH.set(await r.xlen(Keys.DISPATCH_STREAM))
    except Exception:  # noqa: BLE001 - a scrape must still return the event metrics
        log.warning("could not refresh state gauges", exc_info=True)


router = APIRouter(tags=["ops"])


@router.get("/metrics", summary="Prometheus metrics", response_class=Response)
async def metrics(request: Request) -> Response:
    supplied = request.headers.get("authorization", "")
    if settings.metrics_token and not hmac.compare_digest(supplied.encode(), f"Bearer {settings.metrics_token}".encode()):
        raise unauthorized("Metrics token required")
    await _refresh_state_gauges()
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)


class MetricsMiddleware:
    """Pure ASGI middleware (safe for SSE): counts every request and times non-streaming ones,
    labelled by route *template* (e.g. /api/orders/{order_id}) so label cardinality stays bounded."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            template = _route_label(scope)
            method = scope.get("method", "GET") if scope.get("method") in _KNOWN_METHODS else "OTHER"
            HTTP_REQUESTS.labels(method, template, str(status)).inc()
            if not template.endswith(_STREAMING_SUFFIXES):
                HTTP_LATENCY.labels(method, template).observe(time.perf_counter() - start)
