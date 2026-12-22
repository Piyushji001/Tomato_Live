"""ETA model (pure function, unit-tested).

Distance-based: straight-line km x ROAD_FACTOR / RIDER_SPEED_KMPH, plus fixed
handover/drop-off allowances and the remaining kitchen prep time. The ETA is
recomputed on every rider ping and every status change, so it "updates" as the
rider moves.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.common import iso
from app.geo import haversine_km, travel_seconds

ACCEPT_BUFFER_S = 120  # restaurant has not accepted yet
DISPATCH_BUFFER_S = 240  # finding a rider + rider riding to the restaurant (position unknown)
HANDOVER_S = 60  # rider at restaurant -> food in the bag
DROPOFF_S = 60  # parking + handing over to the customer
MIN_PREP_REMAINING_S = 60


@dataclass(frozen=True)
class Eta:
    seconds: int | None
    at: datetime | None
    stage: str
    distance_km: float | None  # remaining road distance on the rider's current leg, if known

    def to_dict(self) -> dict:
        return {
            "seconds": self.seconds,
            "minutes": None if self.seconds is None else round(self.seconds / 60, 1),
            "at": iso(self.at),
            "stage": self.stage,
            "distance_km": None if self.distance_km is None else round(self.distance_km, 3),
        }


def estimate_eta(
    *,
    status: str,
    now: datetime,
    pickup: tuple[float, float],
    dropoff: tuple[float, float],
    rider_pos: tuple[float, float] | None,
    has_rider: bool,
    accepted_at: datetime | None,
    picked_up_at: datetime | None,
    prep_minutes: float,
    speed_kmph: float,
    road_factor: float,
) -> Eta:
    if status == "DELIVERED":
        return Eta(0, now, "delivered", 0.0)
    if status == "CANCELLED":
        return Eta(None, None, "cancelled", None)

    def leg(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
        km = haversine_km(a[0], a[1], b[0], b[1])
        return travel_seconds(km, speed_kmph, road_factor), km * road_factor

    restaurant_to_customer_s, restaurant_to_customer_km = leg(pickup, dropoff)
    prep_s = prep_minutes * 60.0

    if status == "PLACED":
        seconds = ACCEPT_BUFFER_S + prep_s + HANDOVER_S + restaurant_to_customer_s + DROPOFF_S
        return _eta(now, seconds, "awaiting_restaurant", None)

    if status == "ACCEPTED":
        elapsed = (now - accepted_at).total_seconds() if accepted_at else 0.0
        remaining_prep = max(MIN_PREP_REMAINING_S, prep_s - elapsed)
        seconds = remaining_prep + HANDOVER_S + restaurant_to_customer_s + DROPOFF_S
        return _eta(now, seconds, "preparing", None)

    if status == "READY":
        if has_rider and rider_pos is not None:
            to_pickup_s, to_pickup_km = leg(rider_pos, pickup)
            seconds = to_pickup_s + HANDOVER_S + restaurant_to_customer_s + DROPOFF_S
            return _eta(now, seconds, "rider_to_restaurant", to_pickup_km)
        seconds = DISPATCH_BUFFER_S + HANDOVER_S + restaurant_to_customer_s + DROPOFF_S
        return _eta(now, seconds, "rider_to_restaurant" if has_rider else "finding_rider", None)

    if status == "PICKED_UP":
        if rider_pos is not None:
            to_drop_s, to_drop_km = leg(rider_pos, dropoff)
            return _eta(now, to_drop_s + DROPOFF_S, "to_customer", to_drop_km)
        elapsed = (now - picked_up_at).total_seconds() if picked_up_at else 0.0
        seconds = max(60.0, restaurant_to_customer_s - elapsed) + DROPOFF_S
        return _eta(now, seconds, "to_customer", None)

    return Eta(None, None, "unknown", None)


def _eta(now: datetime, seconds: float, stage: str, distance_km: float | None) -> Eta:
    s = int(round(seconds))
    return Eta(s, now + timedelta(seconds=s), stage, distance_km)
