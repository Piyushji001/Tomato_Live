"""Every delay code the ops classifier can produce, with deterministic inputs."""

from datetime import UTC, datetime, timedelta

import pytest

from app.support.delay import LABELS, classify_delay

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
ONLINE = {"id": "r1", "lat": 12.97, "lng": 77.59, "online": True, "last_seen_at": "2026-12-21T11:59:58Z"}
OFFLINE = {**ONLINE, "online": False, "last_seen_at": "2026-12-21T11:55:00Z"}


def ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


def order(status: str, **kw):
    base = {
        "status": status,
        "payment_status": "PAID",
        "rider_id": None,
        "prep_minutes": 15,
        "pickup_lat": 12.9716,
        "pickup_lng": 77.5946,
        "dropoff_lat": 12.9916,
        "dropoff_lng": 77.5946,
        "created_at": ago(60),
        "paid_at": ago(59),
        "accepted_at": None,
        "ready_at": None,
        "assigned_at": None,
        "picked_up_at": None,
        "delivered_at": None,
        "cancelled_at": None,
        "promised_at": NOW + timedelta(minutes=30),
        "cancel_reason": None,
    }
    base.update(kw)
    return base


def classify(o, offers=None, rider=None):
    return classify_delay(o, [], offers or {}, rider, NOW)


def test_on_track():
    d = classify(order("ACCEPTED", created_at=ago(6), paid_at=ago(5.5), accepted_at=ago(5)))
    assert d["code"] == "ON_TRACK" and d["is_late"] is False and d["minutes_late"] == 0.0


def test_awaiting_payment():
    d = classify(order("PLACED", payment_status="PENDING", created_at=ago(8), paid_at=None))
    assert d["code"] == "AWAITING_PAYMENT" and d["stage"] == "payment"
    assert "8.0 min" in d["evidence"][0]


def test_unpaid_but_recent_is_on_track():
    assert classify(order("PLACED", payment_status="PENDING", created_at=ago(2), paid_at=None))["code"] == "ON_TRACK"


def test_restaurant_acceptance_delay():
    d = classify(order("PLACED", created_at=ago(10), paid_at=ago(9)))
    assert d["code"] == "RESTAURANT_ACCEPTANCE_DELAY"


def test_kitchen_prep_delay():
    d = classify(order("ACCEPTED", created_at=ago(40), paid_at=ago(39), accepted_at=ago(25)))
    assert d["code"] == "KITCHEN_PREP_DELAY" and d["stage"] == "prep"


def test_no_rider_available():
    d = classify(order("READY", accepted_at=ago(30), ready_at=ago(6)), offers={"total": 0})
    assert d["code"] == "NO_RIDER_AVAILABLE"


def test_riders_declining_offers():
    d = classify(order("READY", accepted_at=ago(20), ready_at=ago(1.5)), offers={"total": 3, "rejected": 1, "expired": 1, "pending": 1})
    assert d["code"] == "RIDERS_DECLINING_OFFERS"
    assert "2 offer(s)" in d["evidence"][0]


def test_rider_offline_takes_priority():
    o = order("PICKED_UP", rider_id="r1", accepted_at=ago(30), ready_at=ago(20), assigned_at=ago(19), picked_up_at=ago(2))
    assert classify(o, rider=OFFLINE)["code"] == "RIDER_OFFLINE"
    assert classify(o, rider=None)["code"] == "RIDER_OFFLINE"


def test_rider_delayed_to_restaurant():
    o = order("READY", rider_id="r1", accepted_at=ago(40), ready_at=ago(15), assigned_at=ago(14))
    assert classify(o, rider=ONLINE)["code"] == "RIDER_DELAYED_TO_RESTAURANT"


def test_delivery_in_transit_delay():
    o = order("PICKED_UP", rider_id="r1", accepted_at=ago(50), ready_at=ago(40), assigned_at=ago(39), picked_up_at=ago(25))
    d = classify(o, rider=ONLINE)
    assert d["code"] == "DELIVERY_IN_TRANSIT_DELAY" and d["stage"] == "transit"


def test_delivered_on_time():
    o = order(
        "DELIVERED",
        rider_id="r1",
        accepted_at=ago(40),
        ready_at=ago(26),
        assigned_at=ago(25),
        picked_up_at=ago(20),
        delivered_at=ago(10),
        promised_at=ago(5),
    )
    d = classify(o, rider=ONLINE)
    assert d["code"] == "DELIVERED_ON_TIME" and d["is_late"] is False


def test_delivered_late_names_the_worst_stage():
    o = order(
        "DELIVERED",
        rider_id="r1",
        created_at=ago(90),
        paid_at=ago(89),
        accepted_at=ago(88),
        ready_at=ago(48),
        assigned_at=ago(47),
        picked_up_at=ago(40),
        delivered_at=ago(30),
        promised_at=ago(45),
    )
    d = classify(o, rider=ONLINE)
    assert d["code"] == "DELIVERED_LATE" and d["is_late"] is True
    assert d["minutes_late"] == 15.0
    assert d["root_cause"] == "KITCHEN_PREP_DELAY"


def test_cancelled():
    d = classify(order("CANCELLED", cancelled_at=ago(1), cancel_reason="restaurant closed"))
    assert d["code"] == "CANCELLED" and "restaurant closed" in d["evidence"][0]


def test_late_with_healthy_current_stage_blames_earlier_overrun():
    o = order(
        "PICKED_UP",
        rider_id="r1",
        created_at=ago(70),
        paid_at=ago(69),
        accepted_at=ago(68),
        ready_at=ago(30),
        assigned_at=ago(29),
        picked_up_at=ago(2),
        promised_at=ago(5),
    )
    d = classify(o, rider=ONLINE)
    assert d["is_late"] is True and d["code"] == "KITCHEN_PREP_DELAY"


@pytest.mark.parametrize("code", sorted(LABELS))
def test_every_code_has_a_label(code):
    assert LABELS[code]


def test_deterministic():
    o = order("READY", accepted_at=ago(30), ready_at=ago(6))
    assert classify(o) == classify(o)
