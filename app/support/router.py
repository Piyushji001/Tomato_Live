"""POST /api/support/ask - AI support grounded in real order data (M7)."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends

from app import db
from app.errors import AppError, error_responses
from app.metrics import SUPPORT_ANSWERS
from app.orders.service import get_order_for_principal
from app.ratelimit import rate_limit
from app.security import Principal, require_roles
from app.support.agent import answer_question
from app.support.schemas import SupportAnswerOut, SupportAskIn
from app.support.tools import ToolBox

router = APIRouter(prefix="/api/support", tags=["support"], dependencies=[rate_limit("support", 120)])

UUID_IN_TEXT = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


async def _resolve_order_id(principal: Principal, body: SupportAskIn) -> str:
    if body.order_id is not None:
        return str(body.order_id)
    match = UUID_IN_TEXT.search(body.question)
    if match:
        return match.group(0).lower()
    if principal.role == "customer":
        # Most recent active order first, otherwise the most recent order.
        order_id = await db.pool().fetchval(
            "SELECT id FROM orders WHERE customer_id = $1 "
            "ORDER BY (status NOT IN ('DELIVERED', 'CANCELLED')) DESC, created_at DESC LIMIT 1",
            principal.id,
        )
        if order_id is not None:
            return str(order_id)
    raise AppError(404, "ORDER_NOT_FOUND", "No order found to answer about; pass order_id")


@router.post(
    "/ask",
    response_model=SupportAnswerOut,
    summary="Ask support about an order (where is it / why is it late)",
    description=(
        "Answers come only from real order data fetched through tool calls (status, rider location, ETA, timeline, "
        "rule-based delay classification). If an LLM is configured (ANTHROPIC_API_KEY or OPENAI_API_KEY) it writes the "
        "reply by calling those tools; a guardrail rejects any reply whose status does not match the database and falls "
        "back to a deterministic answer. `facts` and `tool_calls` show exactly what the answer was grounded on."
    ),
    responses=error_responses(401, 403, 404, 422, 429),
)
async def ask(body: SupportAskIn, principal: Principal = Depends(require_roles("customer", "admin"))) -> dict:
    order_id = await _resolve_order_id(principal, body)
    order = await get_order_for_principal(principal, order_id)  # 404 / 403 NOT_YOUR_ORDER
    result = await answer_question(body.question, ToolBox(str(order["id"])))
    SUPPORT_ANSWERS.labels(result["provider"], result["guardrail"]).inc()
    return {"order_id": str(order["id"]), "question": body.question, **result}
