"""Bonus: rate limiting returns 429 with Retry-After, per identity (here: per client IP on /api/auth)."""

from __future__ import annotations

import random

import pytest

pytestmark = pytest.mark.integration

AUTH_LIMIT = 40  # AUTH_RATE_LIMIT_PER_MINUTE in tests/conftest.py


async def test_auth_bucket_returns_429_after_limit(api):
    ip = f"10.{random.randint(0, 255)}.{random.randint(0, 255)}.{random.randint(1, 254)}"
    headers = {"X-Forwarded-For": ip}
    body = {"email": "nobody@nowhere.test", "password": "wrong-password"}

    statuses = [(await api.post("/api/auth/login", json=body, headers=headers)).status_code for _ in range(AUTH_LIMIT)]
    assert set(statuses) == {401}, statuses  # under the limit: normal answers

    limited = await api.post("/api/auth/login", json=body, headers=headers)
    assert limited.status_code == 429, limited.text
    error = limited.json()["error"]
    assert error["code"] == "RATE_LIMITED"
    assert error["details"]["bucket"] == "auth"
    assert int(limited.headers["Retry-After"]) >= 1

    # A different client is not affected: the budget is per identity.
    other = await api.post("/api/auth/login", json=body, headers={"X-Forwarded-For": "10.0.0.1"})
    assert other.status_code == 401
