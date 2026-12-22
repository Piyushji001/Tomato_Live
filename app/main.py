"""Tomato Live - one deployable, clear modules.

app/orders    Order API + state machine + idempotent create       (M2)
app/payments  Signed payment webhook + mock provider              (M6)
app/riders    Location ingestion + offers API                     (M3)
app/dispatch  Queue-driven dispatch worker, offers, timeouts      (M4, bonus batching/surge)
app/tracking  SSE realtime gateway + ETA                          (M5)
app/support   AI support agent (tool calls) + delay classifier    (M7)
app/ops       Admin/ops endpoints (delays, invariants, surge)
app/eval      Test hooks for the evaluators (EVAL_ENABLED)
app/auth      JWT auth + roles                                    (M1)
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import db, redis_client
from app.auth.router import bootstrap_admin
from app.auth.router import router as auth_router
from app.config import DEV_JWT_SECRET, settings
from app.dispatch import queue
from app.errors import RequestIdMiddleware, install_error_handlers, request_id_var
from app.eval.demo_accounts import seed_demo_accounts
from app.eval.router import router as eval_router
from app.metrics import MetricsMiddleware
from app.metrics import router as metrics_router
from app.ops.router import router as ops_router
from app.orders.router import router as orders_router
from app.payments.router import router as payments_router
from app.ratelimit import RateLimitHeadersMiddleware
from app.restaurants.router import router as restaurants_router
from app.riders.router import router as riders_router
from app.support.router import router as support_router
from app.tracking.router import router as tracking_router

log = logging.getLogger("tomato")


class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


def _configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.addFilter(_RequestIdFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s [rid=%(request_id)s] %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(settings.log_level.upper())


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    _configure_logging()
    pool = await db.connect(settings.database_url, settings.db_pool_min, settings.db_pool_max)
    await db.run_migrations(pool)
    await redis_client.connect(settings.redis_url)
    await queue.ensure_group()
    await bootstrap_admin()
    await seed_demo_accounts()

    from app.tracking.hub import TrackingHub

    hub = TrackingHub()
    await hub.start()
    app.state.tracking_hub = hub

    worker = None
    if settings.run_worker:
        from app.dispatch.worker import DispatchWorker

        worker = DispatchWorker()
        await worker.start()
    app.state.worker = worker
    if not os.getenv("JWT_SECRET"):
        log.warning("JWT_SECRET is not set: using %s secret", "the DEV" if settings.jwt_secret == DEV_JWT_SECRET else "a random per-boot")
    log.info("tomato live started (env=%s, worker=%s, eval=%s)", settings.env, settings.run_worker, settings.eval_enabled)
    try:
        yield
    finally:
        if worker is not None:
            await worker.stop()
        await hub.stop()
        await redis_client.close()
        await db.close()


DESCRIPTION = """
Order dispatch and live tracking backend.

* **Auth**: `Authorization: Bearer <JWT>`. Get tokens from `/api/auth/register`, `/api/auth/login` or `/api/eval/actors`.
* **Errors**: every error is `{"error": {"code", "message", "details", "request_id"}}`.
* **Order lifecycle**: `PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED` (+ `CANCELLED`). Restaurant can only accept after payment succeeds.
* **Live tracking**: `GET /api/orders/{id}/track` is a Server-Sent Events stream (`snapshot`, `status`, `location` events with ETA).
  Browsers can pass the JWT as `?token=` because EventSource cannot set headers.
"""

TAGS = [
    {"name": "auth", "description": "Register / login (JWT). Roles: customer, restaurant, rider, admin."},
    {"name": "orders", "description": "Order API and state machine."},
    {"name": "tracking", "description": "Realtime tracking (SSE)."},
    {"name": "riders", "description": "Location pings and dispatch offers."},
    {"name": "restaurants", "description": "Restaurant catalogue and menus."},
    {"name": "payments", "description": "Signed payment webhook (+ mock provider)."},
    {"name": "support", "description": "AI support grounded in real order data."},
    {"name": "ops", "description": "Admin/ops: delay classification, invariants, surge."},
    {"name": "eval (test hooks)", "description": "Enabled with EVAL_ENABLED=true."},
]


def create_app() -> FastAPI:
    app = FastAPI(
        title="Tomato Live API",
        version="1.0.0",
        description=DESCRIPTION,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_tags=TAGS,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset", "Retry-After"],
    )
    app.add_middleware(RateLimitHeadersMiddleware)
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)

    for router in (
        auth_router,
        orders_router,
        tracking_router,
        riders_router,
        restaurants_router,
        payments_router,
        support_router,
        ops_router,
        eval_router,
        metrics_router,
    ):
        app.include_router(router)

    @app.get("/health", tags=["ops"])
    async def health() -> JSONResponse:
        checks: dict[str, str] = {}
        try:
            await db.pool().fetchval("SELECT 1")
            checks["postgres"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["postgres"] = f"error: {type(exc).__name__}"
        try:
            await redis_client.client().ping()
            checks["redis"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["redis"] = f"error: {type(exc).__name__}"
        healthy = all(v == "ok" for v in checks.values())
        return JSONResponse({"status": "ok" if healthy else "degraded", "checks": checks}, status_code=200 if healthy else 503)

    _mount_web_app(app)
    return app


FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


class _ImmutableStaticFiles(StaticFiles):
    """Hashed build assets never change, so browsers may cache them for a year."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def _mount_web_app(app: FastAPI) -> None:
    """Serve the built React app (frontend/dist) from the same origin: UI at /, API at /api, docs at /docs.

    No catch-all route: a GET/HEAD that matches nothing *outside* /api falls back to the app shell from the
    404 handler, so real API routes keep their own 404/405 behaviour. Without a build (e.g. in tests),
    / just describes the service.
    """
    index = FRONTEND_DIST / "index.html"
    if not index.is_file():

        @app.get("/", include_in_schema=False)
        async def root() -> dict[str, Any]:
            return {"service": "tomato-live", "docs": "/docs", "health": "/health"}

        return

    app.mount("/assets", _ImmutableStaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")
    dist_root = FRONTEND_DIST.resolve()
    json_404 = app.exception_handlers[StarletteHTTPException]

    async def web_app_or_404(request: Request, exc: StarletteHTTPException) -> Response:
        path = request.url.path
        is_api = path == "/api" or path.startswith("/api/")
        if exc.status_code != 404 or is_api or request.method not in ("GET", "HEAD"):
            return await json_404(request, exc)
        candidate = (FRONTEND_DIST / path.lstrip("/")).resolve()
        if candidate.is_file() and dist_root in candidate.parents:
            return FileResponse(candidate)  # favicon.svg, robots.txt, ...
        # Client-side routes (/orders/123, /rider, ...): the shell must never be cached stale after a deploy.
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    app.add_exception_handler(StarletteHTTPException, web_app_or_404)


app = create_app()
