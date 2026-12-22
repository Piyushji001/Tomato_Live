"""Geometry helpers (pure functions, unit-tested)."""

from __future__ import annotations

import math
import random

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def travel_seconds(straight_km: float, speed_kmph: float, road_factor: float) -> float:
    """Straight-line km -> seconds on roads (road_factor ~1.3 for Indian cities)."""
    if speed_kmph <= 0:
        raise ValueError("speed must be positive")
    return straight_km * road_factor / speed_kmph * 3600.0


def random_point_near(lat: float, lng: float, max_km: float, rng: random.Random | None = None) -> tuple[float, float]:
    """Uniformly random point inside a disc of radius max_km around (lat, lng)."""
    rng = rng or random.Random()
    distance = max_km * math.sqrt(rng.random())
    bearing = rng.random() * 2 * math.pi
    dlat = (distance / EARTH_RADIUS_KM) * math.cos(bearing)
    dlng = (distance / EARTH_RADIUS_KM) * math.sin(bearing) / max(1e-9, math.cos(math.radians(lat)))
    return lat + math.degrees(dlat), lng + math.degrees(dlng)


def move_towards(lat: float, lng: float, to_lat: float, to_lng: float, step_km: float) -> tuple[float, float, bool]:
    """Move step_km from (lat,lng) toward target. Returns (lat, lng, arrived)."""
    remaining = haversine_km(lat, lng, to_lat, to_lng)
    if remaining <= step_km or remaining == 0:
        return to_lat, to_lng, True
    frac = step_km / remaining
    return lat + (to_lat - lat) * frac, lng + (to_lng - lng) * frac, False


def bounding_box(lat: float, lng: float, radius_km: float) -> tuple[float, float, float, float]:
    """(min_lat, max_lat, min_lng, max_lng) that contains the circle. Used for cheap SQL prefilters."""
    dlat = math.degrees(radius_km / EARTH_RADIUS_KM)
    dlng = math.degrees(radius_km / EARTH_RADIUS_KM / max(1e-9, math.cos(math.radians(lat))))
    return lat - dlat, lat + dlat, lng - dlng, lng + dlng
