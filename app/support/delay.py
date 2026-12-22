"""Rule-based delay classification (PURE function - no I/O, fully unit-tested).

Used by ops (`/api/ops/delays`) and by the AI support agent (`classify_delay`
tool). Rules, not an LLM, decide the reason: ops needs the same input to give
the same answer every time, and every reason comes with evidence built from
real timestamps so nobody has to trust a model's guess.

How it works: an order's life is split into stages, each with a threshold.

    stage              starts at     ends at        late if longer than
    payment            created_at    paid_at        5 min
    restaurant_accept  paid_at       accepted_at    3 min
    prep               accepted_at   ready_at       prep_minutes + 5 min
    dispatch           ready_at      assigned_at    3 min (or >= 2 declined/missed offers)
    to_restaurant      assigned_at   picked_up_at   10 min
    transit            picked_up_at  delivered_at   expected road time + 5 min

The stage the order is in now (or the one that overran most, for delivered
orders) names the reason. A rider whose phone has gone silent takes priority
because ops can act on it right away.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from app.common import iso
from app.geo import haversine_km, travel_seconds

PAYMENT_GRACE_MIN = 5.0
RESTAURANT_ACCEPT_GRACE_MIN = 3.0
PREP_GRACE_MIN = 5.0
DISPATCH_GRACE_MIN = 3.0
RIDER_TO_RESTAURANT_MAX_MIN = 10.0
TRANSIT_GRACE_MIN = 5.0
DECLINED_OFFERS_THRESHOLD = 2

LABELS = {
    "ON_TRACK": "On track",
    "AWAITING_PAYMENT": "Waiting for payment confirmation",
    "RESTAURANT_ACCEPTANCE_DELAY": "Restaurant has not accepted the order yet",
    "KITCHEN_PREP_DELAY": "Kitchen is taking longer than expected",
    "NO_RIDER_AVAILABLE": "No rider available nearby",
    "RIDERS_DECLINING_OFFERS": "Nearby riders declined or missed the delivery offer",
    "RIDER_OFFLINE": "Rider's app stopped sending location updates",
    "RIDER_DELAYED_TO_RESTAURANT": "Rider is taking long to reach the restaurant",
    "DELIVERY_IN_TRANSIT_DELAY": "Delivery is taking longer than expected on the road",
    "DELIVERED_ON_TIME": "Delivered on time",
    "DELIVERED_LATE": "Delivered late",
    "CANCELLED": "Order was cancelled",
}

# Stage name -> the delay code it produces when it overruns.
STAGE_CODES = {
    "payment": "AWAITING_PAYMENT",
    "restaurant_accept": "RESTAURANT_ACCEPTANCE_DELAY",
    "prep": "KITCHEN_PREP_DELAY",
    "dispatch": "NO_RIDER_AVAILABLE",
    "to_restaurant": "RIDER_DELAYED_TO_RESTAURANT",
    "transit": "DELIVERY_IN_TRANSIT_DELAY",
}


def _minutes(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return (end - start).total_seconds() / 60.0


def _fmt(minutes: float) -> str:
    return f"{minutes:.1f} min"


def expected_transit_minutes(order: Mapping[str, Any], speed_kmph: float, road_factor: float) -> float:
    km = haversine_km(order["pickup_lat"], order["pickup_lng"], order["dropoff_lat"], order["dropoff_lng"])
    return travel_seconds(km, speed_kmph, road_factor) / 60.0


def _stages(order: Mapping[str, Any], now: datetime, transit_expected_min: float) -> list[dict[str, Any]]:
    """Every stage the order has started, with duration and threshold (in minutes)."""
    prep = float(order.get("prep_minutes") or 15.0)
    paid_at = order.get("paid_at")
    plan = [
        ("payment", order.get("created_at"), paid_at, PAYMENT_GRACE_MIN, PAYMENT_GRACE_MIN),
        ("restaurant_accept", paid_at, order.get("accepted_at"), RESTAURANT_ACCEPT_GRACE_MIN, RESTAURANT_ACCEPT_GRACE_MIN),
        ("prep", order.get("accepted_at"), order.get("ready_at"), prep, prep + PREP_GRACE_MIN),
        ("dispatch", order.get("ready_at"), order.get("assigned_at"), DISPATCH_GRACE_MIN, DISPATCH_GRACE_MIN),
        ("to_restaurant", order.get("assigned_at"), order.get("picked_up_at"), RIDER_TO_RESTAURANT_MAX_MIN, RIDER_TO_RESTAURANT_MAX_MIN),
        ("transit", order.get("picked_up_at"), order.get("delivered_at"), transit_expected_min, transit_expected_min + TRANSIT_GRACE_MIN),
    ]
    stages = []
    for name, start, end, expected, threshold in plan:
        if start is None:
            continue
        in_progress = end is None
        duration = _minutes(start, end or now) or 0.0
        stages.append(
            {
                "stage": name,
                "minutes": round(duration, 1),
                "expected_minutes": round(expected, 1),
                "threshold_minutes": round(threshold, 1),
                "overrun_minutes": round(duration - threshold, 1),
                "in_progress": in_progress,
            }
        )
    return stages


def _evidence_for(stage: Mapping[str, Any]) -> str:
    descriptions = {
        "payment": "Payment confirmation has taken",
        "restaurant_accept": "Restaurant acceptance has taken",
        "prep": "Kitchen prep has taken",
        "dispatch": "Finding a rider has taken",
        "to_restaurant": "Rider's trip to the restaurant has taken",
        "transit": "The ride to the customer has taken",
    }
    verb = descriptions[stage["stage"]] if stage["in_progress"] else descriptions[stage["stage"]].replace("has taken", "took")
    return f"{verb} {_fmt(stage['minutes'])} (expected about {_fmt(stage['expected_minutes'])})"


def _result(
    code: str,
    *,
    stage: str,
    is_late: bool,
    minutes_late: float | None,
    evidence: list[str],
    stages: list[dict[str, Any]],
    root_cause: str | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "label": LABELS[code],
        "is_late": is_late,
        "minutes_late": minutes_late,
        "stage": stage,
        "root_cause": root_cause,
        "evidence": evidence,
        "stages": stages,
    }


def classify_delay(
    order: Mapping[str, Any],
    events: list[Mapping[str, Any]] | None,
    offers_summary: Mapping[str, int] | None,
    rider: Mapping[str, Any] | None,
    now: datetime,
    *,
    speed_kmph: float = 20.0,
    road_factor: float = 1.3,
) -> dict[str, Any]:
    """Explain why an order is (or is not) late. `events` is accepted for evidence/extension; rules use timestamps."""
    status = order["status"]
    offers = dict(offers_summary or {})
    declined = int(offers.get("rejected", 0)) + int(offers.get("expired", 0))
    transit_expected = expected_transit_minutes(order, speed_kmph, road_factor)
    stages = _stages(order, now, transit_expected)
    current = next((s for s in stages if s["in_progress"]), None)

    if status == "CANCELLED":
        reason = order.get("cancel_reason")
        evidence = [f"Cancelled at {iso(order.get('cancelled_at'))}" + (f": {reason}" if reason else "")]
        return _result("CANCELLED", stage="cancelled", is_late=False, minutes_late=None, evidence=evidence, stages=stages)

    reference = order.get("delivered_at") if status == "DELIVERED" else now
    promised = order.get("promised_at")
    late_by = _minutes(promised, reference) if promised else None
    is_late = late_by is not None and late_by > 0
    minutes_late = round(late_by, 1) if is_late else 0.0
    late_note = [f"{_fmt(late_by)} past the promised time ({iso(promised)})"] if is_late and late_by is not None else []

    # Worst completed-or-current overrun: the root cause for late orders.
    overrun = [s for s in stages if s["overrun_minutes"] > 0]
    worst = max(overrun, key=lambda s: s["overrun_minutes"]) if overrun else None

    def root_code(stage: Mapping[str, Any]) -> str:
        if stage["stage"] == "dispatch" and declined >= DECLINED_OFFERS_THRESHOLD:
            return "RIDERS_DECLINING_OFFERS"
        return STAGE_CODES[stage["stage"]]

    if status == "DELIVERED":
        if is_late:
            root = root_code(worst) if worst else None
            evidence = late_note + ([_evidence_for(worst)] if worst else ["No single stage overran; small delays added up"])
            return _result(
                "DELIVERED_LATE",
                stage="delivered",
                is_late=True,
                minutes_late=minutes_late,
                evidence=evidence,
                stages=stages,
                root_cause=root,
            )
        return _result(
            "DELIVERED_ON_TIME",
            stage="delivered",
            is_late=False,
            minutes_late=0.0,
            evidence=[f"Delivered at {iso(order.get('delivered_at'))}, promised by {iso(promised)}"],
            stages=stages,
        )

    stage_name = current["stage"] if current else status.lower()

    # 1. A silent rider is the most actionable problem.
    if order.get("rider_id") and status in ("READY", "PICKED_UP") and (rider is None or not rider.get("online")):
        seen = rider.get("last_seen_at") if rider else None
        evidence = [f"Assigned rider has not sent a location update since {seen}" if seen else "Assigned rider has no recent location"]
        return _result(
            "RIDER_OFFLINE",
            stage=stage_name,
            is_late=is_late,
            minutes_late=minutes_late,
            evidence=evidence + late_note,
            stages=stages,
            root_cause="RIDER_OFFLINE",
        )

    # 2. Riders keep declining / missing the offer while the order waits.
    if status == "READY" and not order.get("rider_id") and declined >= DECLINED_OFFERS_THRESHOLD:
        waited = current["minutes"] if current else 0.0
        evidence = [f"{declined} offer(s) declined or missed by nearby riders; waiting {_fmt(waited)} for a rider"]
        return _result(
            "RIDERS_DECLINING_OFFERS",
            stage="dispatch",
            is_late=is_late,
            minutes_late=minutes_late,
            evidence=evidence + late_note,
            stages=stages,
            root_cause="RIDERS_DECLINING_OFFERS",
        )

    # 3. The current stage is running over its threshold.
    if current and current["overrun_minutes"] > 0:
        code = root_code(current)
        evidence = [_evidence_for(current)]
        if code == "NO_RIDER_AVAILABLE":
            evidence.append(f"{int(offers.get('total', 0))} offer(s) made so far")
        return _result(
            code,
            stage=current["stage"],
            is_late=is_late,
            minutes_late=minutes_late,
            evidence=evidence + late_note,
            stages=stages,
            root_cause=code,
        )

    # 4. Late, but the current stage is fine: blame the earlier stage that overran most.
    if is_late and worst is not None:
        code = root_code(worst)
        return _result(
            code,
            stage=stage_name,
            is_late=True,
            minutes_late=minutes_late,
            evidence=[_evidence_for(worst), *late_note],
            stages=stages,
            root_cause=code,
        )

    evidence = [f"Currently in stage '{stage_name}'", *late_note]
    return _result("ON_TRACK", stage=stage_name, is_late=is_late, minutes_late=minutes_late, evidence=evidence, stages=stages)
