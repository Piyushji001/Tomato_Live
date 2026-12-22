"""Unit tests for the pure matching policy (no I/O)."""

from __future__ import annotations

import pytest

from app.dispatch.candidates import Candidate, HeldOrder, batch_detour_km, rank_candidates
from app.dispatch.surge import surge_factor
from app.riders.location import parse_client_ts

PICKUP = (12.9716, 77.5946)
DROP_NORTH = (13.0016, 77.5946)  # ~3.3 km north of the restaurant
KM = 1 / 111.0  # ~1 km in degrees of latitude

POLICY = dict(batching_enabled=True, max_pickup_gap_km=0.5, max_detour_km=2.0, bonus_km=1.5)


def rank(cands, held=None, **overrides):
    return rank_candidates(PICKUP, DROP_NORTH, cands, held or {}, **{**POLICY, **overrides})


def test_nearest_rider_first():
    ranked = rank([Candidate("far", 3.0, 2, 0), Candidate("near", 0.4, 2, 0), Candidate("mid", 1.2, 2, 0)])
    assert [c.rider_id for c in ranked] == ["near", "mid", "far"]
    assert all(c.batched_with is None for c in ranked)


def test_full_riders_are_excluded():
    ranked = rank([Candidate("full", 0.1, 2, 2), Candidate("free", 2.0, 2, 1)])
    assert [c.rider_id for c in ranked] == ["free"]


def test_tie_break_is_deterministic():
    ranked = rank([Candidate("b", 1.0, 2, 0), Candidate("a", 1.0, 2, 0)])
    assert [c.rider_id for c in ranked] == ["a", "b"]


def test_batching_bonus_prefers_rider_on_same_route():
    # 'batcher' already holds an order from the same restaurant going the same direction.
    held = {"batcher": [HeldOrder("order-a", PICKUP, (PICKUP[0] + 3.0 * KM, PICKUP[1]))]}
    ranked = rank([Candidate("nearest", 0.5, 2, 0), Candidate("batcher", 1.5, 2, 1)], held)
    assert ranked[0].rider_id == "batcher"
    assert ranked[0].batched_with == "order-a"
    assert ranked[0].score == pytest.approx(1.5 - 1.5)


def test_no_batching_when_drop_is_in_opposite_direction():
    held = {"batcher": [HeldOrder("order-a", PICKUP, (PICKUP[0] - 3.0 * KM, PICKUP[1]))]}  # south vs north
    ranked = rank([Candidate("nearest", 0.5, 2, 0), Candidate("batcher", 1.5, 2, 1)], held)
    assert ranked[0].rider_id == "nearest"
    assert all(c.batched_with is None for c in ranked)


def test_no_batching_when_restaurants_are_far_apart():
    other_restaurant = (PICKUP[0], PICKUP[1] + 2.0 * KM)  # ~2 km away > 0.5 km gap
    held = {"batcher": [HeldOrder("order-a", other_restaurant, DROP_NORTH)]}
    ranked = rank([Candidate("nearest", 0.5, 2, 0), Candidate("batcher", 1.5, 2, 1)], held)
    assert ranked[0].rider_id == "nearest"


def test_batching_can_be_disabled():
    held = {"batcher": [HeldOrder("order-a", PICKUP, DROP_NORTH)]}
    ranked = rank([Candidate("nearest", 0.5, 2, 0), Candidate("batcher", 1.5, 2, 1)], held, batching_enabled=False)
    assert ranked[0].rider_id == "nearest"


def test_batch_detour_same_destination_is_zero():
    assert batch_detour_km(HeldOrder("a", PICKUP, DROP_NORTH), PICKUP, DROP_NORTH) == pytest.approx(0.0, abs=1e-9)


def test_surge_factor_floor_and_ratio():
    assert surge_factor(0, 0) == 1.0
    assert surge_factor(3, 10) == 1.0
    assert surge_factor(10, 4) == 2.5
    assert surge_factor(5, 0) == 5.0


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, 1_700_000_000_000),
        (1_699_999_999, 1_699_999_999_000),  # epoch seconds
        (1_699_999_999_500, 1_699_999_999_500),  # epoch ms
        ("1699999999", 1_699_999_999_000),
        ("2023-11-14T22:13:19Z", 1_699_999_999_000),  # ISO
        (1_800_000_000_000, 1_700_000_000_000),  # future -> clamped to now
        ("garbage", 1_700_000_000_000),
    ],
)
def test_parse_client_ts(value, expected):
    assert parse_client_ts(value, 1_700_000_000_000) == expected
