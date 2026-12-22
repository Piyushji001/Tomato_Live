from datetime import UTC, datetime, timedelta

from app.geo import haversine_km
from app.tracking.eta import DROPOFF_S, estimate_eta

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
PICKUP = (12.9716, 77.5946)
DROPOFF = (12.9916, 77.5946)  # ~2.2 km north


def eta(status, **kw):
    base = dict(
        status=status,
        now=NOW,
        pickup=PICKUP,
        dropoff=DROPOFF,
        rider_pos=None,
        has_rider=False,
        accepted_at=None,
        picked_up_at=None,
        prep_minutes=15,
        speed_kmph=20,
        road_factor=1.3,
    )
    base.update(kw)
    return estimate_eta(**base)


def test_terminal_states():
    assert eta("DELIVERED").seconds == 0
    cancelled = eta("CANCELLED")
    assert cancelled.seconds is None and cancelled.stage == "cancelled"


def test_eta_shrinks_through_the_lifecycle():
    placed = eta("PLACED").seconds
    accepted = eta("ACCEPTED", accepted_at=NOW - timedelta(minutes=10)).seconds
    ready = eta("READY").seconds
    picked = eta("PICKED_UP", rider_pos=PICKUP, has_rider=True).seconds
    assert placed > accepted > picked
    assert ready > picked


def test_prep_remaining_counts_down():
    early = eta("ACCEPTED", accepted_at=NOW - timedelta(minutes=1)).seconds
    late = eta("ACCEPTED", accepted_at=NOW - timedelta(minutes=12)).seconds
    assert early - late == 11 * 60


def test_picked_up_eta_uses_distance_to_customer():
    km = haversine_km(*PICKUP, *DROPOFF)
    result = eta("PICKED_UP", rider_pos=PICKUP, has_rider=True)
    expected = km * 1.3 / 20 * 3600 + DROPOFF_S
    assert abs(result.seconds - expected) <= 1
    assert result.stage == "to_customer"
    assert abs(result.distance_km - km * 1.3) < 0.01


def test_eta_decreases_as_rider_approaches():
    far = eta("PICKED_UP", rider_pos=PICKUP, has_rider=True)
    mid = eta("PICKED_UP", rider_pos=((PICKUP[0] + DROPOFF[0]) / 2, PICKUP[1]), has_rider=True)
    near = eta("PICKED_UP", rider_pos=DROPOFF, has_rider=True)
    assert far.seconds > mid.seconds > near.seconds == DROPOFF_S


def test_ready_with_rider_position_goes_via_restaurant():
    result = eta("READY", rider_pos=(12.9616, 77.5946), has_rider=True)
    assert result.stage == "rider_to_restaurant"
    assert result.distance_km > 1
    assert eta("READY").stage == "finding_rider"


def test_eta_at_matches_seconds():
    result = eta("PICKED_UP", rider_pos=PICKUP, has_rider=True)
    assert result.at == NOW + timedelta(seconds=result.seconds)
    assert result.to_dict()["at"].endswith("Z")
