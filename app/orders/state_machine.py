"""Order state machine (pure: no I/O, fully unit-tested).

    PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED
    PLACED, ACCEPTED, READY -> CANCELLED       (never once the food is with the rider)

The table below is the single source of truth for which transitions exist and
which roles may perform them. Business guards that need data (payment status,
assigned rider, ownership) live in the service layer.
"""

from __future__ import annotations

from typing import Any

PLACED = "PLACED"
ACCEPTED = "ACCEPTED"
READY = "READY"
PICKED_UP = "PICKED_UP"
DELIVERED = "DELIVERED"
CANCELLED = "CANCELLED"

STATUSES: tuple[str, ...] = (PLACED, ACCEPTED, READY, PICKED_UP, DELIVERED, CANCELLED)
TERMINAL: frozenset[str] = frozenset({DELIVERED, CANCELLED})

# (from, to) -> roles allowed to perform it
TRANSITIONS: dict[tuple[str, str], frozenset[str]] = {
    (PLACED, ACCEPTED): frozenset({"restaurant", "admin"}),
    (ACCEPTED, READY): frozenset({"restaurant", "admin"}),
    (READY, PICKED_UP): frozenset({"rider", "restaurant", "admin"}),  # restaurant may confirm the handover
    (PICKED_UP, DELIVERED): frozenset({"rider", "admin"}),
    (PLACED, CANCELLED): frozenset({"customer", "restaurant", "admin"}),
    (ACCEPTED, CANCELLED): frozenset({"restaurant", "admin"}),
    (READY, CANCELLED): frozenset({"admin"}),
}


class TransitionError(Exception):
    """A rejected transition; the service turns it into an AppError with the same fields."""

    def __init__(self, status_code: int, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


def normalize_status(value: Any) -> str:
    """'picked up' / 'picked-up' / 'Picked_Up' -> 'PICKED_UP'. Unknown -> TransitionError(422)."""
    if not isinstance(value, str) or not value.strip():
        raise TransitionError(422, "VALIDATION_ERROR", "status must be a non-empty string", {"allowed": list(STATUSES)})
    normalized = "_".join(value.strip().upper().replace("-", " ").replace("_", " ").split())
    if normalized not in STATUSES:
        raise TransitionError(422, "VALIDATION_ERROR", f"Unknown status '{value}'", {"allowed": list(STATUSES)})
    return normalized


def allowed_next(current: str) -> list[str]:
    """Statuses reachable from `current` (by anyone)."""
    return [to for (frm, to) in TRANSITIONS if frm == current]


def validate_transition(current: str, target: str, role: str) -> None:
    """Raise TransitionError if `role` may not move an order from `current` to `target`.

    Checks legality first (409 INVALID_TRANSITION), then the role (403 TRANSITION_NOT_ALLOWED).
    """
    roles = TRANSITIONS.get((current, target))
    if roles is None:
        raise TransitionError(
            409,
            "INVALID_TRANSITION",
            f"Cannot move an order from {current} to {target}",
            {"from": current, "to": target, "allowed_next": allowed_next(current)},
        )
    if role not in roles:
        raise TransitionError(
            403,
            "TRANSITION_NOT_ALLOWED",
            f"Role '{role}' cannot move an order from {current} to {target}",
            {"from": current, "to": target, "allowed_roles": sorted(roles)},
        )
