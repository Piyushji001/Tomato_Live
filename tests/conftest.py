"""Test harness.

Integration tests run against a REAL server (uvicorn subprocess) backed by
real Postgres + Redis, exactly like production. The server is started once per
test session with short timeouts (offer timeout 3s, offline after 5s) so
timing behaviour can be tested quickly.

Env overrides (so several suites can run in parallel without sharing state):
  TEST_DATABASE_URL  default postgresql://postgres@127.0.0.1:5432/tomato_test
  TEST_REDIS_URL     default redis://127.0.0.1:6379/15
  TEST_PORT          default 18765
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import subprocess
import sys
import time
from collections.abc import Iterator

import httpx
import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEST_DB = os.getenv("TEST_DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/tomato_test")
TEST_REDIS = os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
TEST_PORT = int(os.getenv("TEST_PORT", "18765"))

TEST_ENV = {
    "APP_ENV": "test",
    "DATABASE_URL": TEST_DB,
    "REDIS_URL": TEST_REDIS,
    "PORT": str(TEST_PORT),
    "EVAL_ENABLED": "true",
    "SEED_DEMO_ACCOUNTS": "true",
    "JWT_SECRET": "test-secret-not-for-production-0123456789",
    "PAYMENT_WEBHOOK_SECRET": "whsec_aiopen_r2_test",
    "OFFER_TIMEOUT_SECONDS": "3",
    "RIDER_OFFLINE_AFTER_SECONDS": "5",
    "DISPATCH_RETRY_MAX_SECONDS": "1",
    "LLM_PROVIDER": "none",
    "ADMIN_EMAIL": "admin@tomato.test",
    "ADMIN_PASSWORD": "admin-pass-123",
    "RATE_LIMIT_PER_MINUTE": "100000",
    "LOCATION_RATE_LIMIT_PER_MINUTE": "100000",
    "AUTH_RATE_LIMIT_PER_MINUTE": "40",  # low so test_rate_limit.py can trip it (it uses its own X-Forwarded-For IP)
    "LOG_LEVEL": "WARNING",
    "DB_POOL_MAX": "30",
}


def _reset_state() -> None:
    import asyncpg
    import redis

    async def _drop() -> None:
        conn = await asyncpg.connect(TEST_DB)
        try:
            await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        finally:
            await conn.close()

    asyncio.run(_drop())
    redis.Redis.from_url(TEST_REDIS).flushdb()


@pytest.fixture(scope="session")
def test_env() -> dict[str, str]:
    return dict(TEST_ENV)


@pytest.fixture(scope="session")
def server() -> Iterator[str]:
    _reset_state()
    log_path = ROOT / "tests" / f".server-{TEST_PORT}.log"
    base_url = f"http://127.0.0.1:{TEST_PORT}"
    with open(log_path, "w") as log_file:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(TEST_PORT)],
            cwd=ROOT,
            env={**os.environ, **TEST_ENV},
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_until_healthy(proc, base_url, log_path)
            yield base_url
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()


def _wait_until_healthy(proc: subprocess.Popen[bytes], base_url: str, log_path: pathlib.Path, timeout: float = 40) -> None:
    deadline = time.time() + timeout
    while True:
        if proc.poll() is not None:
            pytest.fail("server exited during startup:\n" + log_path.read_text()[-4000:])
        try:
            if httpx.get(base_url + "/health", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.time() > deadline:
            pytest.fail("server did not become healthy:\n" + log_path.read_text()[-4000:])
        time.sleep(0.2)


@pytest.fixture
async def api(server: str):
    async with httpx.AsyncClient(base_url=server, timeout=30) as client:
        yield client
