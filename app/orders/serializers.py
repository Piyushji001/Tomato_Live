"""The one JSON shape for an order, used by every endpoint that returns an order."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.common import iso, money


def dispatch_state(order: Mapping[str, Any]) -> str:
    status = order["status"]
    if status in ("PLACED", "ACCEPTED"):
        return "NOT_STARTED"
    if status == "CANCELLED":
        return "CANCELLED"
    if order.get("rider_id"):
        return "ASSIGNED"
    return "SEARCHING"


def order_to_dict(
    order: Mapping[str, Any],
    *,
    rider: Mapping[str, Any] | None = None,
    eta: Mapping[str, Any] | None = None,
    timeline: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    oid = str(order["id"])
    data: dict[str, Any] = {
        "id": oid,
        "status": order["status"],
        "total": money(order["total"]),
        "subtotal": money(order["subtotal"]),
        "delivery_fee": money(order["delivery_fee"]),
        "currency": order["currency"],
        "payment_status": order["payment_status"],
        "customer_id": str(order["customer_id"]),
        "restaurant_id": str(order["restaurant_id"]),
        "rider_id": str(order["rider_id"]) if order.get("rider_id") else None,
        "items": order["items"],
        "pickup": {"lat": order["pickup_lat"], "lng": order["pickup_lng"]},
        "dropoff": {"lat": order["dropoff_lat"], "lng": order["dropoff_lng"]},
        "notes": order.get("notes"),
        "prep_minutes": order.get("prep_minutes"),
        "promised_at": iso(order.get("promised_at")),
        "dispatch": {
            "state": dispatch_state(order),
            "attempts": order.get("dispatch_attempts", 0),
            "batched_with": str(order["batched_with"]) if order.get("batched_with") else None,
        },
        "cancel_reason": order.get("cancel_reason"),
        "cancelled_by": order.get("cancelled_by"),
        "created_at": iso(order.get("created_at")),
        "updated_at": iso(order.get("updated_at")),
        "timestamps": {
            name: iso(order.get(name))
            for name in (
                "created_at",
                "paid_at",
                "accepted_at",
                "ready_at",
                "assigned_at",
                "picked_up_at",
                "delivered_at",
                "cancelled_at",
            )
        },
        "version": order.get("version"),
        "tracking": {"sse_url": f"/api/orders/{oid}/track"},
    }
    if rider is not None:
        data["rider"] = dict(rider)
    if eta is not None:
        data["eta"] = dict(eta)
    if timeline is not None:
        data["timeline"] = [dict(t) for t in timeline]
    return data


def event_to_dict(event: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "type": event["type"],
        "from_status": event.get("from_status"),
        "to_status": event.get("to_status"),
        "actor_role": event.get("actor_role"),
        "actor_id": event.get("actor_id"),
        "data": event.get("data") or {},
        "at": iso(event["created_at"]),
    }
