import itertools

import pytest

from app.orders.state_machine import (
    STATUSES,
    TERMINAL,
    TRANSITIONS,
    TransitionError,
    allowed_next,
    normalize_status,
    validate_transition,
)

ROLES = ("customer", "restaurant", "rider", "admin")

EXPECTED = {
    ("PLACED", "ACCEPTED"): {"restaurant", "admin"},
    ("ACCEPTED", "READY"): {"restaurant", "admin"},
    ("READY", "PICKED_UP"): {"rider", "restaurant", "admin"},
    ("PICKED_UP", "DELIVERED"): {"rider", "admin"},
    ("PLACED", "CANCELLED"): {"customer", "restaurant", "admin"},
    ("ACCEPTED", "CANCELLED"): {"restaurant", "admin"},
    ("READY", "CANCELLED"): {"admin"},
}


def test_table_matches_spec_exactly():
    assert {k: set(v) for k, v in TRANSITIONS.items()} == EXPECTED


@pytest.mark.parametrize("current,target,role", list(itertools.product(STATUSES, STATUSES, ROLES)))
def test_every_pair_and_role(current, target, role):
    allowed_roles = EXPECTED.get((current, target))
    if allowed_roles is None:
        with pytest.raises(TransitionError) as exc:
            validate_transition(current, target, role)
        assert exc.value.status_code == 409
        assert exc.value.code == "INVALID_TRANSITION"
        assert exc.value.details["from"] == current and exc.value.details["to"] == target
    elif role in allowed_roles:
        validate_transition(current, target, role)  # does not raise
    else:
        with pytest.raises(TransitionError) as exc:
            validate_transition(current, target, role)
        assert exc.value.status_code == 403
        assert exc.value.code == "TRANSITION_NOT_ALLOWED"


def test_terminal_states_have_no_exits():
    for status in TERMINAL:
        assert allowed_next(status) == []


def test_no_cancel_after_pickup():
    for role in ROLES:
        with pytest.raises(TransitionError) as exc:
            validate_transition("PICKED_UP", "CANCELLED", role)
        assert exc.value.status_code == 409


def test_same_status_is_invalid():
    for status in STATUSES:
        with pytest.raises(TransitionError) as exc:
            validate_transition(status, status, "admin")
        assert exc.value.code == "INVALID_TRANSITION"


def test_allowed_next_reports_options():
    assert set(allowed_next("PLACED")) == {"ACCEPTED", "CANCELLED"}
    assert set(allowed_next("READY")) == {"PICKED_UP", "CANCELLED"}


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("accepted", "ACCEPTED"),
        ("Picked_Up", "PICKED_UP"),
        ("picked up", "PICKED_UP"),
        ("picked-up", "PICKED_UP"),
        ("  delivered ", "DELIVERED"),
        ("CANCELLED", "CANCELLED"),
    ],
)
def test_normalize_status(raw, expected):
    assert normalize_status(raw) == expected


@pytest.mark.parametrize("raw", ["", "  ", "SHIPPED", None, 5])
def test_normalize_status_rejects_unknown(raw):
    with pytest.raises(TransitionError) as exc:
        normalize_status(raw)
    assert exc.value.status_code == 422
