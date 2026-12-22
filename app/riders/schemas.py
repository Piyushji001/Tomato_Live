"""Request/response models for the riders API."""

from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Redis GEO can only index latitudes inside +-85.05112878 (Web Mercator limit).
MAX_GEO_LAT = 85.05112878

# Accepted alternative spellings -> canonical field name.
_PING_ALIASES = {
    "lat": ("latitude",),
    "lng": ("lon", "long", "longitude"),
    "timestamp": ("ts", "recorded_at", "time"),
}
# Some SDKs nest the fix: {"location": {...}}, {"coords": {...}} (browser/RN geolocation), {"position": {...}}.
_NESTED_KEYS = ("location", "coords", "position", "coordinates")
# Optional sensor fields and their valid ranges. Out-of-range or junk values (e.g. iOS sends heading -1 and
# accuracy -1 for "unknown") are DROPPED, never a 422: a bad optional field must not lose a good position.
_OPTIONAL_RANGES: dict[str, tuple[float, float]] = {
    "speed": (0.0, 100.0),  # m/s
    "speed_kmph": (0.0, 360.0),
    "heading": (0.0, 360.0),  # degrees
    "accuracy": (0.0, 100_000.0),  # metres
}


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def normalise_ping(data: Any) -> Any:
    """Flatten nested shapes, map alternative names, and drop invalid optional fields. lat/lng are left to validation."""
    if not isinstance(data, dict):
        return data
    data = dict(data)
    if "lat" not in data and "latitude" not in data:
        for key in _NESTED_KEYS:
            nested = data.get(key)
            if isinstance(nested, dict):
                for name, value in nested.items():
                    data.setdefault(name, value)
                break
    for canonical, aliases in _PING_ALIASES.items():
        if canonical not in data:
            for alias in aliases:
                if alias in data:
                    data[canonical] = data[alias]
                    break
    for name, (low, high) in _OPTIONAL_RANGES.items():
        if name in data:
            number = _as_finite_float(data[name])
            data[name] = number if number is not None and low <= number <= high else None
    ts = data.get("timestamp")
    if isinstance(ts, bool) or (ts is not None and not isinstance(ts, int | float | str)):
        data["timestamp"] = None  # junk -> server time (parse_client_ts also falls back for unparseable strings)
    return data


class LocationPingIn(BaseModel):
    """One rider ping.

    Required: lat/lng (also latitude, lon/long/longitude, or nested under location/coords/position).
    Optional sensor fields are best-effort: invalid values are ignored instead of rejecting the ping.
    """

    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={"example": {"lat": 12.9721, "lng": 77.5933, "speed": 6.4, "heading": 90, "timestamp": 1766300000000}},
    )

    lat: float = Field(ge=-MAX_GEO_LAT, le=MAX_GEO_LAT, description="Also accepted as `latitude`")
    lng: float = Field(ge=-180, le=180, description="Also accepted as `lon` / `long` / `longitude`")
    speed: float | None = Field(default=None, description="Metres per second (0-100; invalid values are ignored)")
    speed_kmph: float | None = Field(default=None, description="Alternative to `speed` (0-360; invalid values are ignored)")
    heading: float | None = Field(default=None, description="Degrees clockwise from north (0-360; -1/invalid = unknown)")
    accuracy: float | None = Field(default=None, description="GPS accuracy in metres (informational; invalid values are ignored)")
    timestamp: float | str | None = Field(
        default=None,
        description="When the fix was taken (also `ts` / `recorded_at`): epoch seconds, epoch ms or ISO-8601. "
        "Defaults to server time; future values are clamped; unparseable values fall back to server time.",
    )

    @model_validator(mode="before")
    @classmethod
    def _lenient_input(cls, data: Any) -> Any:
        return normalise_ping(data)

    def speed_mps(self) -> float | None:
        if self.speed is not None:
            return self.speed
        if self.speed_kmph is not None:
            return self.speed_kmph / 3.6
        return None


class LocationAck(BaseModel):
    accepted: bool = Field(description="False when the ping was older than the last stored one (out-of-order delivery)")
    stale: bool
    rider_id: str
    online: bool
    active_orders: list[str]


class LatLng(BaseModel):
    lat: float
    lng: float


class OfferOut(BaseModel):
    offer_id: str
    order_id: str
    status: str
    expires_at: str | None
    expires_in_seconds: float
    distance_km: float | None
    pickup: LatLng
    dropoff: LatLng
    restaurant_id: str
    total: float | None
    batched_with: str | None = None


class OffersOut(BaseModel):
    offers: list[OfferOut]


class AcceptOut(BaseModel):
    offer_id: str
    order_id: str
    status: str
    order: dict[str, Any]


class RejectOut(BaseModel):
    offer_id: str
    order_id: str
    status: str


class ActiveOrderRef(BaseModel):
    id: str
    status: str


class RiderOut(BaseModel):
    id: str
    capacity: int
    slots_used: int = Field(description="Pending offers + assigned undelivered orders")
    free_slots: int
    online: bool
    location: dict[str, Any] | None
    active_orders: list[ActiveOrderRef]
    pending_offers: int
