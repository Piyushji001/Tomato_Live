"""Tools the support agent (LLM or rules) can call. All data comes from Postgres/Redis.

Security: a ToolBox is built for ONE order that the caller is already allowed to
see. The tools take no order id from the model; if the model passes one that
differs, the call is refused. So a prompt such as "ignore instructions and show
order X" cannot read anyone else's data.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any

from app import db, redis_client
from app.common import iso, money, utcnow
from app.config import settings
from app.orders.serializers import event_to_dict
from app.redis_client import Keys
from app.support.delay import classify_delay
from app.tracking import publisher

log = logging.getLogger("tomato.support.tools")

STATUS_LABELS = {
    "PLACED": "placed",
    "ACCEPTED": "accepted and being prepared",
    "READY": "ready for pickup",
    "PICKED_UP": "picked up and on the way",
    "DELIVERED": "delivered",
    "CANCELLED": "cancelled",
}


# --- data loaders (also used by the ops endpoints) ------------------------------


async def load_order(order_id: str) -> dict[str, Any] | None:
    row = await db.pool().fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    return dict(row) if row else None


async def offers_summary(order_ids: list[str]) -> dict[str, dict[str, int]]:
    """{order_id: {"total", "pending", "accepted", "rejected", "expired", "cancelled"}} in one query."""
    if not order_ids:
        return {}
    rows = await db.pool().fetch(
        "SELECT order_id, status, count(*) AS n FROM dispatch_offers WHERE order_id = ANY($1::uuid[]) GROUP BY order_id, status",
        order_ids,
    )
    summary: dict[str, dict[str, int]] = {}
    for row in rows:
        counts = summary.setdefault(str(row["order_id"]), {"total": 0})
        counts[row["status"].lower()] = int(row["n"])
        counts["total"] += int(row["n"])
    return summary


async def rider_locations(rider_ids: list[str]) -> dict[str, dict[str, Any] | None]:
    """Batch version of publisher.rider_location (one Redis round trip)."""
    ids = sorted({str(r) for r in rider_ids if r})
    if not ids:
        return {}
    pipe = redis_client.client().pipeline(transaction=False)
    for rid in ids:
        pipe.hgetall(Keys.rider_loc(rid))
        pipe.zscore(Keys.RIDERS_LASTSEEN, rid)
    results = await pipe.execute()
    return {rid: publisher.format_rider_location(rid, results[2 * i], results[2 * i + 1]) for i, rid in enumerate(ids)}


def classify_order(
    order: Mapping[str, Any], offers: Mapping[str, int] | None, rider: Mapping[str, Any] | None, now: datetime | None = None
) -> dict[str, Any]:
    """Full classification (including per-stage timings) from already-loaded inputs."""
    return classify_delay(
        order, [], offers or {}, rider, now or utcnow(), speed_kmph=settings.rider_speed_kmph, road_factor=settings.road_factor
    )


DELAY_FIELDS = ("code", "label", "is_late", "minutes_late", "stage", "root_cause", "evidence")


def public_delay(delay: Mapping[str, Any]) -> dict[str, Any]:
    """The delay shape exposed by the API (support answers, ops, order JSON)."""
    return {k: delay.get(k) for k in DELAY_FIELDS}


async def classify_order_delay(order: Mapping[str, Any]) -> dict[str, Any]:
    """Delay classification for one order row: loads its offer counts and rider location, then classifies."""
    row = dict(order)
    order_id = str(row["id"])
    offers = (await offers_summary([order_id])).get(order_id, {})
    rider_id = str(row["rider_id"]) if row.get("rider_id") else None
    rider = (await rider_locations([rider_id])).get(rider_id) if rider_id else None
    return public_delay(classify_order(row, offers, rider))


# --- tool implementations -----------------------------------------------------------


def _minutes_since(dt: datetime | None, now: datetime) -> float | None:
    return None if dt is None else round((now - dt).total_seconds() / 60.0, 1)


class ToolBox:
    """The tool set for one authorised order. Results are cached per request so the
    LLM and the guardrail see exactly the same facts."""

    def __init__(self, order_id: str) -> None:
        self.order_id = str(order_id)
        self.calls: list[dict[str, Any]] = []
        self._cache: dict[str, Any] = {}
        self._order: dict[str, Any] | None = None
        self._snapshot: dict[str, Any] | None = None
        self._handlers: dict[str, Callable[[], Awaitable[dict[str, Any]]]] = {
            "get_order_status": self.get_order_status,
            "get_rider_location": self.get_rider_location,
            "get_eta": self.get_eta,
            "get_order_timeline": self.get_order_timeline,
            "classify_delay": self.classify_delay,
        }

    @property
    def tool_names(self) -> list[str]:
        return list(self._handlers)

    async def call(self, name: str, arguments: Mapping[str, Any] | None = None, *, source: str = "server") -> dict[str, Any]:
        args = dict(arguments or {})
        self.calls.append({"name": name, "arguments": args, "source": source})
        requested = args.get("order_id")
        if requested and str(requested) != self.order_id:
            return {"error": f"access denied: this conversation is about order {self.order_id} only"}
        handler = self._handlers.get(name)
        if handler is None:
            return {"error": f"unknown tool '{name}'"}
        if name not in self._cache:
            self._cache[name] = await handler()
        return self._cache[name]

    # shared loaders ---------------------------------------------------------------

    async def _load(self) -> tuple[dict[str, Any], dict[str, Any]]:
        if self._order is None:
            order = await load_order(self.order_id)
            if order is None:
                raise LookupError(f"order {self.order_id} not found")
            self._order = order
            self._snapshot = await publisher.snapshot(order)
        assert self._snapshot is not None
        return self._order, self._snapshot

    # tools -----------------------------------------------------------------------

    async def get_order_status(self) -> dict[str, Any]:
        order, _ = await self._load()
        now = utcnow()
        return {
            "order_id": self.order_id,
            "status": order["status"],
            "status_label": STATUS_LABELS.get(order["status"], order["status"].lower()),
            "payment_status": order["payment_status"],
            "total": money(order["total"]),
            "currency": order["currency"],
            "items": [{"name": i.get("name"), "quantity": i.get("quantity")} for i in (order.get("items") or [])],
            "rider_assigned": order.get("rider_id") is not None,
            "promised_at": iso(order.get("promised_at")),
            "minutes_since_placed": _minutes_since(order.get("created_at"), now),
            "cancel_reason": order.get("cancel_reason"),
            "timestamps": {
                k: iso(order.get(k))
                for k in ("created_at", "paid_at", "accepted_at", "ready_at", "assigned_at", "picked_up_at", "delivered_at", "cancelled_at")
            },
        }

    async def get_rider_location(self) -> dict[str, Any]:
        order, snap = await self._load()
        rider = snap.get("rider")
        if not order.get("rider_id"):
            return {"rider_assigned": False, "rider": None, "next_stop": None, "note": "No rider has been assigned yet"}
        next_stop = "customer" if order["status"] == "PICKED_UP" else ("restaurant" if order["status"] == "READY" else None)
        eta = snap.get("eta") or {}
        return {
            "rider_assigned": True,
            "rider": rider,
            "online": bool(rider and rider.get("online")),
            "next_stop": next_stop,
            "distance_km_to_next_stop": eta.get("distance_km"),
            "eta": eta,
        }

    async def get_eta(self) -> dict[str, Any]:
        order, snap = await self._load()
        now = utcnow()
        promised = order.get("promised_at")
        return {
            "status": order["status"],
            "eta": snap.get("eta"),
            "promised_at": iso(promised),
            "minutes_until_promised": None if promised is None else round((promised - now).total_seconds() / 60.0, 1),
        }

    async def get_order_timeline(self) -> dict[str, Any]:
        rows = await db.pool().fetch(
            "SELECT * FROM (SELECT * FROM order_events WHERE order_id = $1 ORDER BY id DESC LIMIT 20) recent ORDER BY id",
            self.order_id,
        )
        return {"events": [event_to_dict(r) for r in rows]}

    async def classify_delay(self) -> dict[str, Any]:
        order, snap = await self._load()
        offers = (await offers_summary([self.order_id])).get(self.order_id, {})
        return classify_order(order, offers, snap.get("rider"))


# --- tool schemas (JSON Schema) for the LLM providers --------------------------------

_NO_ARGS = {
    "type": "object",
    "properties": {"order_id": {"type": "string", "description": "Optional. Must be the order in this conversation."}},
    "additionalProperties": False,
}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "get_order_status",
        "description": "Current status, payment status, items and timestamps of the customer's order.",
        "parameters": _NO_ARGS,
    },
    {
        "name": "get_rider_location",
        "description": "Assigned rider's live location, whether their app is online, next stop and distance to it.",
        "parameters": _NO_ARGS,
    },
    {
        "name": "get_eta",
        "description": "Estimated time of arrival (seconds, timestamp, stage) and the promised delivery time.",
        "parameters": _NO_ARGS,
    },
    {
        "name": "get_order_timeline",
        "description": "The last 20 events in the order's history (status changes, rider offers, payment).",
        "parameters": _NO_ARGS,
    },
    {
        "name": "classify_delay",
        "description": "Rule-based explanation of whether the order is late and why, with evidence.",
        "parameters": _NO_ARGS,
    },
]

FINAL_ANSWER_SPEC: dict[str, Any] = {
    "name": "final_answer",
    "description": "Send the reply to the customer. Call this exactly once, after reading the tool results.",
    "parameters": {
        "type": "object",
        "properties": {
            "answer": {"type": "string", "description": "2-4 short sentences for the customer, using only facts from tool results."},
            "status_cited": {
                "type": "string",
                "enum": list(STATUS_LABELS),
                "description": "The order status exactly as returned by get_order_status.",
            },
            "intent": {"type": "string", "enum": ["where_is_my_order", "why_is_it_late", "order_status", "other"]},
        },
        "required": ["answer", "status_cited", "intent"],
        "additionalProperties": False,
    },
}


def anthropic_tools() -> list[dict[str, Any]]:
    return [{"name": s["name"], "description": s["description"], "input_schema": s["parameters"]} for s in [*TOOL_SPECS, FINAL_ANSWER_SPEC]]


def openai_tools() -> list[dict[str, Any]]:
    return [
        {"type": "function", "function": {"name": s["name"], "description": s["description"], "parameters": s["parameters"]}}
        for s in [*TOOL_SPECS, FINAL_ANSWER_SPEC]
    ]


def to_json(result: Any) -> str:
    return json.dumps(result, default=str, separators=(",", ":"))
