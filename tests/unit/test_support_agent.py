"""Support agent: intent detection, guardrail, rules answers and both LLM tool loops (mocked HTTP)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.support.agent import answer_question, check_answer, detect_intent, rules_answer
from app.support.llm import AnthropicProvider, LLMError, OpenAICompatibleProvider

ORDER_ID = "11111111-2222-3333-4444-555555555555"


class FakeTools:
    """Stands in for the DB-backed ToolBox: same interface, fixed facts."""

    def __init__(self, status: str = "PICKED_UP", rider: bool = True, late: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        rider_obj = {"id": "r1", "lat": 12.97, "lng": 77.59, "online": True, "last_seen_at": "2026-12-21T11:59:58Z"} if rider else None
        self.results = {
            "get_order_status": {
                "order_id": ORDER_ID,
                "status": status,
                "payment_status": "PAID",
                "rider_assigned": rider,
                "cancel_reason": None,
                "timestamps": {
                    "paid_at": "2026-12-21T11:30:00Z",
                    "accepted_at": "2026-12-21T11:31:00Z",
                    "picked_up_at": "2026-12-21T11:54:00Z",
                    "delivered_at": None,
                },
            },
            "get_rider_location": {
                "rider_assigned": rider,
                "rider": rider_obj,
                "online": rider,
                "next_stop": "customer" if rider else None,
            },
            "get_eta": {
                "status": status,
                "eta": {"seconds": 420, "at": "2026-12-21T12:07:00Z", "stage": "to_customer", "distance_km": 1.8},
                "promised_at": "2026-12-21T12:05:00Z",
            },
            "get_order_timeline": {"events": []},
            "classify_delay": {
                "code": "DELIVERY_IN_TRANSIT_DELAY" if late else "ON_TRACK",
                "label": "Delivery is taking longer than expected on the road" if late else "On track",
                "is_late": late,
                "minutes_late": 4.0 if late else 0.0,
                "stage": "transit",
                "root_cause": None,
                "evidence": ["The ride to the customer has taken 14.0 min (expected about 8.6 min)"],
            },
        }

    async def call(self, name, arguments=None, *, source="server"):
        self.calls.append({"name": name, "arguments": dict(arguments or {}), "source": source})
        return self.results[name]


# --- intent + guardrail ---------------------------------------------------------------


@pytest.mark.parametrize(
    "question,intent",
    [
        ("Where is my order?", "where_is_my_order"),
        ("how long until it arrives", "where_is_my_order"),
        ("Why is it late??", "why_is_it_late"),
        ("it's taking so long", "why_is_it_late"),
        ("any update on the status", "order_status"),
        ("hello", "other"),
    ],
)
def test_detect_intent(question, intent):
    assert detect_intent(question) == intent


TRUTH_PICKED = {"status": "PICKED_UP", "rider_assigned": True}
TRUTH_READY_NO_RIDER = {"status": "READY", "rider_assigned": False}


def test_guardrail_accepts_consistent_answer():
    assert check_answer("Your order was picked up and will be delivered in about 7 minutes.", "PICKED_UP", TRUTH_PICKED) is None


def test_guardrail_rejects_wrong_cited_status():
    assert "cited status" in check_answer("On its way.", "DELIVERED", TRUTH_PICKED)


def test_guardrail_rejects_invented_delivery():
    assert "DELIVERED" in check_answer("Good news, your order has been delivered!", "PICKED_UP", TRUTH_PICKED)


def test_guardrail_rejects_invented_cancellation():
    assert check_answer("Your order was cancelled by the restaurant.", "PICKED_UP", TRUTH_PICKED) is not None


def test_guardrail_rejects_pickup_claim_before_pickup():
    assert check_answer("The rider has picked up your food.", "READY", TRUTH_READY_NO_RIDER) is not None


def test_guardrail_rejects_rider_position_when_no_rider():
    assert "no rider" in check_answer("Your rider is 2 km away.", "READY", TRUTH_READY_NO_RIDER)


# --- rules answers ------------------------------------------------------------------------


async def test_rules_answer_where_is_my_order_uses_real_numbers():
    tools = FakeTools()
    result = await answer_question("Where is my order?", tools, use_configured_provider=False)
    assert result["provider"] == "rules" and result["guardrail"] == "rules_only"
    assert result["facts"]["status"] == "PICKED_UP"
    assert "picked up" in result["answer"] and "1.8 km" in result["answer"] and "7 minutes" in result["answer"]
    assert {c["name"] for c in result["tool_calls"]} >= {"get_order_status", "get_rider_location", "get_eta", "classify_delay"}


async def test_rules_answer_why_late():
    result = await answer_question("why is it late", FakeTools(late=True), use_configured_provider=False)
    assert result["intent"] == "why_is_it_late"
    assert "4 minutes past the promised time" in result["answer"]
    assert "longer than expected" in result["answer"]


def test_rules_answer_not_late_says_so():
    facts = {
        "status": "ACCEPTED",
        "payment_status": "PAID",
        "rider_assigned": False,
        "promised_at": "2026-12-21T12:30:00Z",
        "timestamps": {"accepted_at": "2026-12-21T11:55:00Z"},
        "eta": {"seconds": 900, "at": "2026-12-21T12:15:00Z"},
    }
    answer = rules_answer("why_is_it_late", facts, {"code": "ON_TRACK", "is_late": False})
    assert "isn't late" in answer and "being prepared" in answer and "rider" not in answer.lower()


# --- LLM loops with mocked HTTP --------------------------------------------------------------


def anthropic_transport(final_input: dict[str, Any], seen: list[dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        assert request.headers["x-api-key"] == "test-key"
        assert body["tool_choice"] == {"type": "any"}
        if len(seen) == 1:
            return httpx.Response(
                200,
                json={
                    "content": [
                        {"type": "text", "text": "Let me check."},
                        {"type": "tool_use", "id": "tu_1", "name": "get_order_status", "input": {}},
                        {"type": "tool_use", "id": "tu_2", "name": "get_eta", "input": {}},
                    ],
                    "stop_reason": "tool_use",
                },
            )
        # second turn must carry our tool results
        results = body["messages"][-1]["content"]
        assert {r["tool_use_id"] for r in results} == {"tu_1", "tu_2"}
        assert json.loads(results[0]["content"])["status"] == "PICKED_UP"
        return httpx.Response(
            200,
            json={"content": [{"type": "tool_use", "id": "tu_3", "name": "final_answer", "input": final_input}], "stop_reason": "tool_use"},
        )

    return httpx.MockTransport(handler)


async def test_anthropic_tool_loop_passes_guardrail():
    seen: list[dict[str, Any]] = []
    final = {
        "answer": "Your order is on its way and about 1.8 km away - roughly 7 minutes.",
        "status_cited": "PICKED_UP",
        "intent": "where_is_my_order",
    }
    client = httpx.AsyncClient(transport=anthropic_transport(final, seen))
    provider = AnthropicProvider("test-key", "claude-test", client=client)
    tools = FakeTools()
    result = await answer_question("where is my order", tools, provider=provider)
    assert result["provider"] == "anthropic" and result["guardrail"] == "passed" and result["model"] == "claude-test"
    assert result["answer"] == final["answer"]
    assert any(c["by"] == "llm" and c["name"] == "get_eta" for c in result["tool_calls"])
    assert len(seen) == 2


async def test_anthropic_hallucinated_status_is_replaced():
    seen: list[dict[str, Any]] = []
    final = {"answer": "Great news, your order has been delivered!", "status_cited": "DELIVERED", "intent": "where_is_my_order"}
    client = httpx.AsyncClient(transport=anthropic_transport(final, seen))
    result = await answer_question("where is my order", FakeTools(), provider=AnthropicProvider("test-key", client=client))
    assert result["guardrail"] == "replaced_llm_answer" and result["provider"] == "rules"
    assert "delivered!" not in result["answer"] and "picked up" in result["answer"]
    assert "cited status" in result["llm"]["rejected"]


def openai_transport(final_args: dict[str, Any], seen: list[dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        assert request.url.path.endswith("/chat/completions")
        assert request.headers["authorization"] == "Bearer sk-test"
        assert body["tool_choice"] == "required"
        if len(seen) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {"id": "call_1", "type": "function", "function": {"name": "classify_delay", "arguments": "{}"}},
                                    {
                                        "id": "call_2",
                                        "type": "function",
                                        "function": {"name": "get_order_status", "arguments": json.dumps({"order_id": "someone-elses"})},
                                    },
                                ],
                            }
                        }
                    ]
                },
            )
        tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in tool_msgs] == ["call_1", "call_2"]
        assert json.loads(tool_msgs[0]["content"])["code"] == "DELIVERY_IN_TRANSIT_DELAY"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_3",
                                    "type": "function",
                                    "function": {"name": "final_answer", "arguments": json.dumps(final_args)},
                                },
                            ],
                        }
                    }
                ]
            },
        )

    return httpx.MockTransport(handler)


async def test_openai_tool_loop_passes_guardrail():
    seen: list[dict[str, Any]] = []
    final = {
        "answer": "Sorry for the wait - traffic slowed the rider; about 7 minutes to go.",
        "status_cited": "PICKED_UP",
        "intent": "why_is_it_late",
    }
    client = httpx.AsyncClient(transport=openai_transport(final, seen))
    provider = OpenAICompatibleProvider("sk-test", "gpt-test", base_url="https://llm.example/v1", client=client)
    tools = FakeTools(late=True)
    result = await answer_question("why is it late?", tools, provider=provider)
    assert result["provider"] == "openai" and result["guardrail"] == "passed" and result["intent"] == "why_is_it_late"
    assert len(seen) == 2


async def test_openai_http_error_falls_back_to_rules():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500, text="boom")))
    provider = OpenAICompatibleProvider("sk-test", base_url="https://llm.example/v1", client=client)
    result = await answer_question("where is my order", FakeTools(), provider=provider)
    assert result["guardrail"] == "replaced_llm_answer" and result["provider"] == "rules"
    assert "HTTP 500" in result["llm"]["error"]


async def test_model_must_call_a_tool():
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"content": [{"type": "text", "text": "It's delivered."}]}))
    )
    with pytest.raises(LLMError):
        await AnthropicProvider("k", client=client).run("sys", "q", FakeTools())


async def test_toolbox_refuses_other_order_ids():
    from app.support.tools import ToolBox

    box = ToolBox(ORDER_ID)
    result = await box.call("get_order_status", {"order_id": "99999999-2222-3333-4444-555555555555"}, source="llm")
    assert "access denied" in result["error"]
    assert box.calls[-1]["source"] == "llm"


# --- review fixes: total LLM deadline, request aliases, classify_order_delay ------------------


async def test_slow_llm_hits_total_deadline_and_falls_back():
    import asyncio
    import time

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, json={"content": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(slow))
    started = time.perf_counter()
    result = await answer_question("where is my order", FakeTools(), provider=AnthropicProvider("k", client=client), llm_timeout=0.3)
    assert time.perf_counter() - started < 2
    assert result["guardrail"] == "replaced_llm_answer" and result["provider"] == "rules"
    assert result["llm"]["error"] == "llm_timeout" and result["llm"]["timeout_seconds"] == 0.3
    assert "picked up" in result["answer"]


@pytest.mark.parametrize("question_key", ["question", "message", "query", "text", "q"])
@pytest.mark.parametrize("order_key", ["order_id", "orderId"])
def test_support_request_aliases(question_key, order_key):
    from app.support.schemas import SupportAskIn

    body = SupportAskIn.model_validate({question_key: "where is my order?", order_key: ORDER_ID})
    assert body.question == "where is my order?" and str(body.order_id) == ORDER_ID


def test_support_request_still_requires_a_question():
    from pydantic import ValidationError

    from app.support.schemas import SupportAskIn

    with pytest.raises(ValidationError):
        SupportAskIn.model_validate({"order_id": ORDER_ID})


async def test_classify_order_delay_loads_offers_and_rider(monkeypatch):
    from datetime import timedelta

    from app.common import utcnow
    from app.support import tools

    now = utcnow()
    seen = {}

    async def fake_offers(ids):
        seen["offers"] = ids
        return {ids[0]: {"total": 2, "rejected": 1, "expired": 1}}

    async def fake_riders(ids):
        seen["riders"] = ids
        return {}

    monkeypatch.setattr(tools, "offers_summary", fake_offers)
    monkeypatch.setattr(tools, "rider_locations", fake_riders)
    order = {
        "id": ORDER_ID,
        "status": "READY",
        "payment_status": "PAID",
        "rider_id": None,
        "prep_minutes": 15,
        "pickup_lat": 12.97,
        "pickup_lng": 77.59,
        "dropoff_lat": 12.99,
        "dropoff_lng": 77.59,
        "created_at": now - timedelta(minutes=30),
        "paid_at": now - timedelta(minutes=29),
        "accepted_at": now - timedelta(minutes=28),
        "ready_at": now - timedelta(minutes=2),
        "assigned_at": None,
        "picked_up_at": None,
        "delivered_at": None,
        "cancelled_at": None,
        "promised_at": now + timedelta(minutes=10),
        "cancel_reason": None,
    }
    delay = await tools.classify_order_delay(order)
    assert delay["code"] == "RIDERS_DECLINING_OFFERS"
    assert set(delay) == set(tools.DELAY_FIELDS)
    assert seen["offers"] == [ORDER_ID] and "riders" not in seen  # no rider -> no Redis lookup
