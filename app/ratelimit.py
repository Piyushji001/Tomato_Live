"""Bonus: per-identity fixed-window rate limiting backed by Redis.

The subject is the JWT user id when present (so each rider/customer has their
own budget), otherwise the client IP. If Redis is unavailable we fail OPEN:
rate limiting must never take the API down.
"""

from __future__ import annotations

import logging
import time

from fastapi import Depends, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import redis_client
from app.config import settings
from app.errors import AppError
from app.redis_client import Keys
from app.security import peek_subject

log = logging.getLogger("tomato.ratelimit")


def _client_ip(request: Request) -> str:
    """The client address as resolved by uvicorn's proxy-headers handling.

    We never read X-Forwarded-For ourselves: uvicorn only honours it from proxies listed in
    FORWARDED_ALLOW_IPS, so a client cannot spoof a fresh identity to escape its budget.
    """
    return request.client.host if request.client else "unknown"


def rate_limit(bucket: str, limit_per_minute: int | None = None):
    """Returns a dependency. Usage: APIRouter(dependencies=[rate_limit("api")])."""

    async def _dependency(request: Request) -> None:
        if not settings.rate_limit_enabled:
            return
        limit = limit_per_minute or settings.rate_limit_per_minute
        subject = peek_subject(request) or f"ip:{_client_ip(request)}"
        now = time.time()
        window = int(now // 60)
        key = Keys.rate_limit(bucket, subject, window)
        try:
            pipe = redis_client.client().pipeline(transaction=False)
            pipe.incr(key)
            pipe.expire(key, 70)
            count, _ = await pipe.execute()
        except Exception:  # noqa: BLE001 - fail open
            log.warning("rate limiter unavailable, allowing request", exc_info=True)
            return
        reset = max(1, int(60 - (now % 60)))
        _remember_budget(request, limit, max(0, limit - count), reset)
        if count > limit:
            retry_after = max(1, int(60 - (now % 60)))
            raise AppError(
                429,
                "RATE_LIMITED",
                f"Too many requests: limit is {limit}/minute for '{bucket}'",
                details={"limit_per_minute": limit, "bucket": bucket, "retry_after_seconds": retry_after},
                headers={"Retry-After": str(retry_after), "X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": "0"},
            )

    return Depends(_dependency)


def location_rate_limit():
    return rate_limit("location", settings.location_rate_limit_per_minute)


def _remember_budget(request: Request, limit: int, remaining: int, reset: int) -> None:
    """Keep the tightest budget seen for this request (a route can sit behind two buckets)."""
    current = getattr(request.state, "rate_limit", None)
    if current is None or remaining < current[1]:
        request.state.rate_limit = (limit, remaining, reset)


class RateLimitHeadersMiddleware:
    """Adds X-RateLimit-Limit / -Remaining / -Reset to every rate-limited response, not only to 429s,
    so clients can slow down before they are throttled. Pure ASGI, so it is safe for SSE."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                budget = (scope.get("state") or {}).get("rate_limit")
                if budget:
                    limit, remaining, reset = budget
                    headers = [(k, v) for k, v in message.get("headers", []) if not k.lower().startswith(b"x-ratelimit-")]
                    headers += [
                        (b"x-ratelimit-limit", str(limit).encode()),
                        (b"x-ratelimit-remaining", str(remaining).encode()),
                        (b"x-ratelimit-reset", str(reset).encode()),
                    ]
                    message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)
