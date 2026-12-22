"""Request/response models for the AI support endpoint."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class SupportAskIn(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {"order_id": "3f0c6b8e-6a2f-4c55-9d43-1f0d5f6b2a10", "question": "Where is my order? Why is it late?"}
        }
    )

    order_id: UUID | None = Field(
        default=None,
        validation_alias=AliasChoices("order_id", "orderId"),
        description="Order to ask about (alias: orderId). If omitted we use an order id found in the question, "
        "else your most recent active order.",
    )
    question: str = Field(
        min_length=1,
        max_length=1000,
        validation_alias=AliasChoices("question", "message", "query", "text", "q"),
        description="The customer's question (aliases: message, query, text, q).",
    )


class DelayOut(BaseModel):
    code: str = Field(
        description="ON_TRACK, AWAITING_PAYMENT, RESTAURANT_ACCEPTANCE_DELAY, KITCHEN_PREP_DELAY, NO_RIDER_AVAILABLE, "
        "RIDERS_DECLINING_OFFERS, RIDER_OFFLINE, RIDER_DELAYED_TO_RESTAURANT, DELIVERY_IN_TRANSIT_DELAY, "
        "DELIVERED_ON_TIME, DELIVERED_LATE, CANCELLED"
    )
    label: str
    is_late: bool
    minutes_late: float | None = None
    stage: str
    root_cause: str | None = None
    evidence: list[str] = []


class ToolCallOut(BaseModel):
    name: str
    arguments: dict[str, Any] = {}
    by: Literal["server", "llm"] = "server"


class SupportAnswerOut(BaseModel):
    order_id: str
    question: str
    intent: Literal["where_is_my_order", "why_is_it_late", "order_status", "other"]
    answer: str
    facts: dict[str, Any] = Field(description="The real data the answer was built from (status, rider, eta, promised_at, delay...)")
    delay: DelayOut
    tool_calls: list[ToolCallOut]
    provider: Literal["anthropic", "openai", "rules"]
    model: str | None = None
    grounded: bool = True
    guardrail: Literal["passed", "replaced_llm_answer", "rules_only"]
    llm: dict[str, Any] | None = Field(default=None, description="Present when an LLM answer was attempted but rejected or failed")
