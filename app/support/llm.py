"""LLM providers for the support agent (plain httpx, no SDKs).

Both providers run the same loop:
  1. send the question + tool definitions, forcing a tool call
  2. execute every tool the model asks for (via the order-scoped ToolBox)
  3. send the results back; repeat until the model calls `final_answer`
Forcing a tool call on every turn means the model can never reply without
reading real data first, and must finish through `final_answer`, whose
`status_cited` field the guardrail checks.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.config import settings
from app.support.tools import anthropic_tools, openai_tools, to_json

log = logging.getLogger("tomato.support.llm")

MAX_ROUNDS = 5
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-4-5"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"


class LLMError(Exception):
    """Anything that should make us fall back to the deterministic answer."""


class ToolExecutor(Protocol):
    async def call(self, name: str, arguments: dict[str, Any] | None = None, *, source: str = "server") -> dict[str, Any]: ...


@dataclass
class LLMResult:
    answer: str
    status_cited: str
    intent: str
    provider: str
    model: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


def _final(args: dict[str, Any], provider: str, model: str, calls: list[dict[str, Any]]) -> LLMResult:
    answer = str(args.get("answer") or "").strip()
    if not answer:
        raise LLMError("final_answer had an empty answer")
    return LLMResult(
        answer=answer,
        status_cited=str(args.get("status_cited") or "").strip().upper(),
        intent=str(args.get("intent") or "other"),
        provider=provider,
        model=model,
        tool_calls=calls,
    )


async def _post(client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
    try:
        resp = await client.post(url, headers=headers, json=body)
    except httpx.HTTPError as exc:
        raise LLMError(f"LLM request failed: {type(exc).__name__}") from exc
    if resp.status_code >= 400:
        raise LLMError(f"LLM returned HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        return resp.json()
    except ValueError as exc:
        raise LLMError("LLM returned invalid JSON") from exc


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str, model: str | None = None, client: httpx.AsyncClient | None = None) -> None:
        self.api_key = api_key
        self.model = model or DEFAULT_ANTHROPIC_MODEL
        self._client = client

    async def run(self, system: str, user_message: str, tools: ToolExecutor) -> LLMResult:
        client = self._client or httpx.AsyncClient(timeout=settings.llm_timeout_seconds)
        headers = {"x-api-key": self.api_key, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"}
        messages: list[dict[str, Any]] = [{"role": "user", "content": user_message}]
        calls: list[dict[str, Any]] = []
        try:
            for _ in range(MAX_ROUNDS):
                data = await _post(
                    client,
                    ANTHROPIC_URL,
                    headers,
                    {
                        "model": self.model,
                        "max_tokens": 700,
                        "temperature": 0,
                        "system": system,
                        "messages": messages,
                        "tools": anthropic_tools(),
                        "tool_choice": {"type": "any"},  # must call a tool every turn; finishes via final_answer
                    },
                )
                blocks = data.get("content") or []
                tool_uses = [b for b in blocks if b.get("type") == "tool_use"]
                if not tool_uses:
                    raise LLMError("model replied without calling a tool")
                for block in tool_uses:
                    if block.get("name") == "final_answer":
                        return _final(block.get("input") or {}, self.name, self.model, calls)
                messages.append({"role": "assistant", "content": blocks})
                results = []
                for block in tool_uses:
                    args = block.get("input") or {}
                    calls.append({"name": block["name"], "arguments": args})
                    output = await tools.call(block["name"], args, source="llm")
                    results.append({"type": "tool_result", "tool_use_id": block["id"], "content": to_json(output)})
                messages.append({"role": "user", "content": results})
            raise LLMError(f"no final_answer after {MAX_ROUNDS} rounds")
        finally:
            if self._client is None:
                await client.aclose()


class OpenAICompatibleProvider:
    """OpenAI Chat Completions API; also works with Groq, Gemini (OpenAI endpoint), OpenRouter via OPENAI_BASE_URL."""

    name = "openai"

    def __init__(
        self, api_key: str, model: str | None = None, base_url: str | None = None, client: httpx.AsyncClient | None = None
    ) -> None:
        self.api_key = api_key
        self.model = model or DEFAULT_OPENAI_MODEL
        self.url = (base_url or settings.openai_base_url).rstrip("/") + "/chat/completions"
        self._client = client

    async def run(self, system: str, user_message: str, tools: ToolExecutor) -> LLMResult:
        client = self._client or httpx.AsyncClient(timeout=settings.llm_timeout_seconds)
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}, {"role": "user", "content": user_message}]
        calls: list[dict[str, Any]] = []
        try:
            for _ in range(MAX_ROUNDS):
                data = await _post(
                    client,
                    self.url,
                    headers,
                    {
                        "model": self.model,
                        "temperature": 0,
                        "messages": messages,
                        "tools": openai_tools(),
                        "tool_choice": "required",
                    },
                )
                try:
                    message = data["choices"][0]["message"]
                except (KeyError, IndexError, TypeError) as exc:
                    raise LLMError("unexpected chat completion shape") from exc
                tool_calls = message.get("tool_calls") or []
                if not tool_calls:
                    raise LLMError("model replied without calling a tool")
                parsed = []
                for tc in tool_calls:
                    fn = tc.get("function") or {}
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except ValueError as exc:
                        raise LLMError("tool arguments were not valid JSON") from exc
                    if fn.get("name") == "final_answer":
                        return _final(args, self.name, self.model, calls)
                    parsed.append((tc.get("id"), fn.get("name"), args))
                messages.append({"role": "assistant", "content": message.get("content"), "tool_calls": tool_calls})
                for call_id, name, args in parsed:
                    calls.append({"name": name, "arguments": args})
                    output = await tools.call(str(name), args, source="llm")
                    messages.append({"role": "tool", "tool_call_id": call_id, "content": to_json(output)})
            raise LLMError(f"no final_answer after {MAX_ROUNDS} rounds")
        finally:
            if self._client is None:
                await client.aclose()


Provider = AnthropicProvider | OpenAICompatibleProvider


def configured_provider() -> Provider | None:
    """LLM_PROVIDER=auto picks Anthropic if ANTHROPIC_API_KEY is set, else OpenAI-compatible if OPENAI_API_KEY, else none."""
    choice = settings.llm_provider
    model = settings.llm_model or None
    if choice in ("anthropic", "auto") and settings.anthropic_api_key:
        return AnthropicProvider(settings.anthropic_api_key, model)
    if choice in ("openai", "auto") and settings.openai_api_key:
        return OpenAICompatibleProvider(settings.openai_api_key, model)
    return None
