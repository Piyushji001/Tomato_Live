"""Postgres access: one asyncpg pool, a tiny migration runner, and a retry helper.

We use plain SQL (no ORM) on purpose: the concurrency guarantees of this
system live in a handful of conditional UPDATE statements, and they are much
easier to read and reason about when you can see the SQL.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import asyncpg

log = logging.getLogger("tomato.db")

T = TypeVar("T")

_pool: asyncpg.Pool | None = None

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
_MIGRATION_LOCK_ID = 727_001  # pg_advisory_lock key so two instances never migrate at once


async def _init_connection(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    await conn.set_type_codec("json", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def connect(dsn: str, min_size: int = 2, max_size: int = 20) -> asyncpg.Pool:
    global _pool
    _pool = await asyncpg.create_pool(
        dsn,
        min_size=min_size,
        max_size=max_size,
        command_timeout=15,
        init=_init_connection,
    )
    return _pool


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database pool is not initialised")
    return _pool


async def close() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def run_migrations(p: asyncpg.Pool, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply migrations/*.sql in filename order, each exactly once."""
    applied_now: list[str] = []
    async with p.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", _MIGRATION_LOCK_ID)
        try:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (" " version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            done = {r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations")}
            for path in sorted(directory.glob("*.sql")):
                if path.stem in done:
                    continue
                async with conn.transaction():
                    await conn.execute(path.read_text())
                    await conn.execute("INSERT INTO schema_migrations (version) VALUES ($1)", path.stem)
                applied_now.append(path.stem)
                log.info("applied migration %s", path.stem)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", _MIGRATION_LOCK_ID)
    return applied_now


_RETRYABLE = (asyncpg.exceptions.DeadlockDetectedError, asyncpg.exceptions.SerializationError)


async def with_retry(fn: Callable[[], Awaitable[T]], attempts: int = 3) -> T:
    """Re-run a whole transaction if Postgres aborts it for a deadlock/serialization failure.

    Our lock ordering (orders -> dispatch_offers -> riders) should make deadlocks
    impossible; this is a belt-and-braces safety net.
    """
    for attempt in range(1, attempts + 1):
        try:
            return await fn()
        except _RETRYABLE:
            if attempt == attempts:
                raise
            log.warning("retrying transaction after deadlock/serialization failure (attempt %s)", attempt)
            await asyncio.sleep(0.02 * attempt)
    raise RuntimeError("unreachable")


def record_to_dict(record: asyncpg.Record | None) -> dict[str, Any] | None:
    return dict(record) if record is not None else None
