"""The error envelope is the same for every failure, including unhandled bugs (500)."""

from __future__ import annotations

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

from app.errors import AppError, RequestIdMiddleware, install_error_handlers


class Body(BaseModel):
    n: int


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("bug")

    @app.get("/conflict")
    async def conflict() -> None:
        raise AppError(409, "SOMETHING_CONFLICTS", "nope", {"x": 1})

    @app.post("/validate")
    async def validate(body: Body) -> dict:
        return {"n": body.n}

    return app


async def _client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=_app(), raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_unhandled_error_uses_envelope_and_keeps_request_id():
    async with await _client() as client:
        resp = await client.get("/boom", headers={"X-Request-ID": "req-123"})
    assert resp.status_code == 500
    assert resp.headers["x-request-id"] == "req-123"
    assert resp.json() == {
        "error": {"code": "INTERNAL_ERROR", "message": "Something went wrong on our side", "details": None, "request_id": "req-123"}
    }


async def test_app_error_and_validation_error_share_the_envelope():
    async with await _client() as client:
        conflict = await client.get("/conflict")
        invalid = await client.post("/validate", json={"n": "not-a-number"})
        missing = await client.get("/does-not-exist")
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "SOMETHING_CONFLICTS"
    assert conflict.json()["error"]["request_id"] == conflict.headers["x-request-id"]
    assert invalid.status_code == 422 and invalid.json()["error"]["code"] == "VALIDATION_ERROR"
    assert invalid.json()["error"]["details"][0]["field"] == "body.n"
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"
