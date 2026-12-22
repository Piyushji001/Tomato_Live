"""Minimal SSE client for tests: collects parsed events from a stream in a background task."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx

from tests.helpers import wait_until


@dataclass
class SSEStream:
    status_code: int | None = None
    content_type: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    retry: int | None = None
    closed_by_server: bool = False
    task: asyncio.Task | None = None

    def of_type(self, event_type: str) -> list[dict[str, Any]]:
        """Events whose JSON `type` matches (the server sends unnamed SSE messages)."""
        return [e for e in self.events if e["type"] == event_type]

    async def wait_for(self, predicate, timeout: float = 10.0) -> dict[str, Any]:
        async def _find():
            return next((e for e in self.events if predicate(e)), None)

        return await wait_until(_find, timeout=timeout, interval=0.05)

    async def close(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass


async def _consume(stream: SSEStream, base_url: str, path: str, headers: dict[str, str] | None, params: dict[str, str] | None) -> None:
    async with (
        httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(10.0, read=60.0)) as client,
        client.stream("GET", path, headers=headers, params=params) as resp,
    ):
        stream.status_code = resp.status_code
        stream.content_type = resp.headers.get("content-type")
        if resp.status_code != 200:
            await resp.aread()
            return
        block: dict[str, str] = {}
        async for line in resp.aiter_lines():
            if line == "":
                if "data" in block:
                    data = json.loads(block["data"])
                    # `event` is the SSE event name ("message" when unnamed); `type` is the kind inside the JSON.
                    stream.events.append(
                        {"event": block.get("event", "message"), "type": data.get("type"), "id": block.get("id"), "data": data}
                    )
                elif "retry" in block:
                    stream.retry = int(block["retry"])
                block = {}
                continue
            if line.startswith(":"):
                stream.comments.append(line[1:].strip())
                continue
            name, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            block[name] = block.get(name, "") + value if name == "data" else value
        stream.closed_by_server = True


async def open_sse(base_url: str, path: str, *, headers: dict[str, str] | None = None, params: dict[str, str] | None = None) -> SSEStream:
    stream = SSEStream()
    stream.task = asyncio.create_task(_consume(stream, base_url, path, headers, params))

    async def _started():
        return stream.status_code is not None or stream.task.done()

    await wait_until(_started, timeout=10)
    return stream
