"""Support agent: answers "where is my order?" / "why is it late?" from real data only.

Flow for one question:
  1. Detect the intent from keywords (cheap, deterministic).
  2. Fetch the ground truth through the same order-scoped tools the LLM uses
     (status, rider location, ETA, delay classification).
  3. If an LLM is configured, let it call tools and write the reply via `final_answer`.
  4. GUARDRAIL: the reply must cite the real status and must not claim a status
     the order is not in, or mention a rider when there is none. If it fails, or
     the LLM errors or times out, we answer with the deterministic template.
So the customer never gets an invented status, with or without an LLM.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from app.common import utcnow
from app.config import settings
from app.support.llm import LLMError, Provider, configured_provider
from app.support.tools import STATUS_LABELS, public_delay

log = logging.getLogger("tomato.support.agent")


DISPLAY_TZ = ZoneInfo(settings.display_timezone)

SYSTEM_PROMPT = """You are Tomato's customer support assistant for food delivery orders.
Rules:
- Answer ONLY from tool results. Call get_order_status first; call get_rider_location, get_eta or classify_delay when relevant.
- Never guess or invent an order status, rider location, time or reason. If a tool does not give a fact, say you don't have it.
- Be short (2-4 sentences), warm and specific: use concrete numbers (minutes, km) from the tools.
- For "why is it late" questions, use classify_delay and explain its reason in plain words.
- Tool timestamps are UTC ISO-8601; prefer relative phrasing ("in about 7 minutes") over clock times.
- Finish by calling final_answer with status_cited set to the exact status from get_order_status."""

INTENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "why_is_it_late",
        re.compile(r"\b(late|delay\w*|taking (so )?long|why|slow|still (waiting|not)|not (here|arrived) yet|so long)\b", re.I),
    ),
    ("where_is_my_order", re.compile(r"\b(where|track\w*|location|eta|how long|when will|arriv\w*|reach\w*|far|rider)\b", re.I)),
    ("order_status", re.compile(r"\b(status|update|progress|happening|confirm\w*)\b", re.I)),
]


class ToolBoxLike(Protocol):
    calls: list[dict[str, Any]]

    async def call(self, name: str, arguments: Mapping[str, Any] | None = None, *, source: str = "server") -> dict[str, Any]: ...


def detect_intent(question: str) -> str:
    for intent, pattern in INTENT_PATTERNS:
        if pattern.search(question):
            return intent
    return "other"


# --- guardrail -------------------------------------------------------------------

_CLAIMS: dict[str, re.Pattern[str]] = {
    "DELIVERED": re.compile(
        r"\b(has|have|had|was|were|is|got|been)\s+(already\s+|successfully\s+)?delivered\b|\bdelivered\s+(successfully|already)\b", re.I
    ),
    "CANCELLED": re.compile(r"\bcancel+ed\b", re.I),
    "PICKED_UP": re.compile(r"\b(has|have|was|been|got)\s+(already\s+)?picked\s*up\b|\bon (its|the) way to you\b", re.I),
}
_PICKED_UP_ALLOWED = {"PICKED_UP", "DELIVERED"}
_RIDER_POSITION = re.compile(
    r"\b(rider|delivery partner|driver)\b[^.]*\b(away|km|kilomet\w*|nearby|is at|on (his|her|their|the) way|arriving|close)\b", re.I
)


def check_answer(answer: str, status_cited: str, truth: Mapping[str, Any]) -> str | None:
    """Return None if the LLM answer is consistent with the real data, else the reason it is rejected."""
    status = truth["status"]
    if not answer.strip():
        return "empty answer"
    if status_cited.upper() != status:
        return f"cited status {status_cited or '<none>'} but the order is {status}"
    for claimed, pattern in _CLAIMS.items():
        if pattern.search(answer):
            if claimed == "PICKED_UP" and status in _PICKED_UP_ALLOWED:
                continue
            if claimed != "PICKED_UP" and claimed == status:
                continue
            return f"answer claims {claimed} but the order is {status}"
    if not truth.get("rider_assigned") and _RIDER_POSITION.search(answer):
        return "answer describes a rider but no rider is assigned"
    return None


# --- deterministic answers -----------------------------------------------------------


def _mins(value: float | None) -> str:
    if value is None:
        return "a few minutes"
    n = max(1, round(value))
    return f"{n} minute" if n == 1 else f"{n} minutes"


def _clock(iso_ts: str | None) -> str | None:
    """Wall-clock time in the city's timezone (DISPLAY_TIMEZONE, default Asia/Kolkata), e.g. '19:42 IST'."""
    if not iso_ts:
        return None
    try:
        local = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).astimezone(DISPLAY_TZ)
    except ValueError:
        return None
    return f"{local:%H:%M} {local.tzname()}"


def _since(iso_ts: str | None, now: datetime) -> float | None:
    if not iso_ts:
        return None
    return (now - datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))).total_seconds() / 60.0


def _eta_sentence(eta: Mapping[str, Any] | None) -> str:
    if not eta or eta.get("seconds") is None:
        return ""
    clock = _clock(eta.get("at"))
    return f"Estimated arrival: about {_mins(eta['seconds'] / 60)}" + (f" (around {clock})." if clock else ".")


def status_sentence(facts: Mapping[str, Any], now: datetime) -> str:
    """One sentence describing where the order is, built only from facts."""
    status = facts["status"]
    ts = facts.get("timestamps") or {}
    eta = facts.get("eta") or {}
    distance = eta.get("distance_km")
    if status == "PLACED":
        if facts.get("payment_status") != "PAID":
            return "Your order has been placed, but we're still waiting for the payment to be confirmed; the restaurant starts once it is."
        return f"Your order is placed and paid, and we're waiting for the restaurant to accept it (paid {_mins(_since(ts.get('paid_at'), now))} ago)."
    if status == "ACCEPTED":
        return f"The restaurant accepted your order {_mins(_since(ts.get('accepted_at'), now))} ago and it's being prepared."
    if status == "READY":
        if not facts.get("rider_assigned"):
            return "Your food is ready for pickup at the restaurant and we're assigning the nearest available rider."
        where = f", about {distance:.1f} km from the restaurant" if distance is not None else ""
        return f"Your food is ready for pickup and your rider is heading to the restaurant{where}."
    if status == "PICKED_UP":
        where = f" The rider is about {distance:.1f} km away." if distance is not None else ""
        return f"Your order was picked up {_mins(_since(ts.get('picked_up_at'), now))} ago and is on its way to you.{where}"
    if status == "DELIVERED":
        clock = _clock(ts.get("delivered_at"))
        return f"Your order was delivered {_mins(_since(ts.get('delivered_at'), now))} ago" + (f" (at {clock})." if clock else ".")
    if status == "CANCELLED":
        reason = facts.get("cancel_reason")
        return "Your order was cancelled" + (f" (reason: {reason})." if reason else ".")
    return f"Your order status is {STATUS_LABELS.get(status, status)}."


def rules_answer(intent: str, facts: Mapping[str, Any], delay: Mapping[str, Any], now: datetime | None = None) -> str:
    now = now or utcnow()
    status = facts["status"]
    parts: list[str] = []
    active = status not in ("DELIVERED", "CANCELLED")
    if intent == "why_is_it_late" and active:
        if delay.get("is_late"):
            parts.append(f"Sorry for the wait - your order is {_mins(delay.get('minutes_late'))} past the promised time.")
        if delay.get("code") not in (None, "ON_TRACK"):
            reason = str(delay.get("label", "")).rstrip(".")
            evidence = (delay.get("evidence") or [""])[0].rstrip(".")
            parts.append(f"Reason: {reason[:1].lower() + reason[1:]}" + (f" ({evidence})." if evidence else "."))
        elif not delay.get("is_late"):
            promised = _clock(facts.get("promised_at"))
            parts.append("Good news: your order isn't late" + (f"; it's promised by {promised}." if promised else "."))
    elif intent == "why_is_it_late" and status == "DELIVERED" and delay.get("is_late"):
        parts.append(f"Sorry - your order arrived {_mins(delay.get('minutes_late'))} later than promised.")
        if delay.get("root_cause"):
            parts.append(f"The main cause was: {(delay.get('evidence') or [''])[-1].rstrip('.').lower()}.")
    parts.append(status_sentence(facts, now))
    rider = facts.get("rider")
    if active and facts.get("rider_assigned") and rider is not None and not rider.get("online"):
        parts.append(
            "Your rider's app hasn't sent a location update recently, so the map may be a little behind; we're keeping an eye on it."
        )
    if active:
        parts.append(_eta_sentence(facts.get("eta")))
    return " ".join(p for p in parts if p).strip()


# --- orchestration ---------------------------------------------------------------------


async def gather_facts(tools: ToolBoxLike) -> tuple[dict[str, Any], dict[str, Any]]:
    """Ground truth for the answer and the guardrail, via the order-scoped tools."""
    status = await tools.call("get_order_status")
    rider = await tools.call("get_rider_location")
    eta = await tools.call("get_eta")
    delay = await tools.call("classify_delay")
    facts = {
        "order_id": status.get("order_id"),
        "status": status["status"],
        "payment_status": status.get("payment_status"),
        "rider_assigned": bool(status.get("rider_assigned")),
        "rider": rider.get("rider"),
        "rider_online": rider.get("online") if status.get("rider_assigned") else None,
        "next_stop": rider.get("next_stop"),
        "eta": eta.get("eta"),
        "promised_at": eta.get("promised_at"),
        "minutes_late": delay.get("minutes_late"),
        "cancel_reason": status.get("cancel_reason"),
        "timestamps": status.get("timestamps"),
        "delay": {k: delay.get(k) for k in ("code", "label", "is_late", "minutes_late", "stage")},
    }
    return facts, delay


async def answer_question(
    question: str,
    tools: ToolBoxLike,
    *,
    provider: Provider | None = None,
    use_configured_provider: bool = True,
    llm_timeout: float | None = None,
) -> dict[str, Any]:
    """`llm_timeout` is the TOTAL budget for the whole LLM tool loop (all rounds), default LLM_TIMEOUT_SECONDS."""
    intent = detect_intent(question)
    facts, delay = await gather_facts(tools)
    llm = provider if provider is not None else (configured_provider() if use_configured_provider else None)

    result: dict[str, Any] = {
        "intent": intent,
        "facts": facts,
        "delay": public_delay(delay),
        "grounded": True,
        "provider": "rules",
        "model": None,
        "guardrail": "rules_only",
    }

    if llm is not None:
        user_message = f"Order id: {facts['order_id']}\nCustomer question: {question}"
        budget = llm_timeout if llm_timeout is not None else settings.llm_timeout_seconds
        try:
            # One deadline for the whole multi-round loop, so a slow model can never hold the request hostage.
            reply = await asyncio.wait_for(llm.run(SYSTEM_PROMPT, user_message, tools), timeout=budget)
            violation = check_answer(reply.answer, reply.status_cited, facts)
            if violation is None:
                result.update(
                    answer=reply.answer,
                    provider=reply.provider,
                    model=reply.model,
                    guardrail="passed",
                    intent=reply.intent if reply.intent in {p[0] for p in INTENT_PATTERNS} | {"other"} else intent,
                )
                result["tool_calls"] = _public_calls(tools.calls)
                return result
            log.warning("LLM answer rejected by guardrail: %s", violation)
            result["llm"] = {"provider": llm.name, "model": llm.model, "rejected": violation}
        except TimeoutError:
            log.warning("LLM exceeded its %.1fs budget, using rules answer", budget)
            result["llm"] = {"provider": llm.name, "model": llm.model, "error": "llm_timeout", "timeout_seconds": budget}
        except LLMError as exc:
            log.warning("LLM failed, using rules answer: %s", exc)
            result["llm"] = {"provider": llm.name, "model": llm.model, "error": str(exc)[:200]}
        except Exception as exc:
            log.exception("unexpected LLM failure, using rules answer")
            result["llm"] = {"provider": llm.name, "model": llm.model, "error": str(exc)[:200]}
        result["guardrail"] = "replaced_llm_answer"

    result["answer"] = rules_answer(intent, facts, delay)
    result["tool_calls"] = _public_calls(tools.calls)
    return result


def _public_calls(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"name": c["name"], "arguments": c.get("arguments") or {}, "by": c.get("source", "server")} for c in calls]
