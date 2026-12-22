"""Test hooks used by the evaluators' automated tests. Disabled unless EVAL_ENABLED=true."""

from __future__ import annotations

import random
import time
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app import db, redis_client
from app.common import new_id
from app.config import settings
from app.errors import AppError, error_responses
from app.eval.invariants import check_invariants
from app.geo import random_point_near
from app.redis_client import Keys
from app.security import create_token

router = APIRouter(prefix="/api/eval", tags=["eval (test hooks)"])

DEFAULT_MENU = [
    {"id": "m1", "name": "Margherita Pizza", "price": 249.0},
    {"id": "m2", "name": "Chicken Biryani", "price": 299.0},
    {"id": "m3", "name": "Paneer Butter Masala", "price": 229.0},
    {"id": "m4", "name": "Masala Dosa", "price": 119.0},
    {"id": "m5", "name": "Cold Coffee", "price": 99.0},
]


GEO_MAX_LAT = 85.05  # Redis GEO cannot store latitudes beyond +-85.05112878


def _clamp_lat(lat: float) -> float:
    return max(-GEO_MAX_LAT, min(GEO_MAX_LAT, lat))


def require_eval_enabled() -> None:
    if not settings.eval_enabled:
        # Pretend the route does not exist on deployments without the flag.
        raise AppError(404, "NOT_FOUND", "Not found")


class Near(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ActorsIn(BaseModel):
    riders: int = Field(default=0, ge=0, le=2000)
    restaurants: int = Field(default=0, ge=0, le=500)
    customers: int = Field(default=0, ge=0, le=5000)
    near: Near = Field(default_factory=lambda: Near(lat=12.9716, lng=77.5946))
    rider_capacity: int = Field(default_factory=lambda: settings.default_rider_capacity, ge=1, le=10)
    spread_km: float = Field(default=2.0, gt=0, le=20, description="Optional: actors are placed uniformly within this radius of `near`")

    model_config = {
        "json_schema_extra": {
            "example": {"riders": 5, "restaurants": 2, "customers": 3, "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 2}
        }
    }


@router.post("/actors", dependencies=[Depends(require_eval_enabled)], responses=error_responses(404, 422))
async def create_actors(body: ActorsIn) -> dict[str, list[dict[str, Any]]]:
    """Create riders (online, placed near `near`), restaurants and customers, and return JWTs for each."""
    rng = random.Random()
    users: list[tuple[Any, ...]] = []
    riders: list[dict[str, Any]] = []
    restaurants: list[dict[str, Any]] = []
    customers: list[dict[str, Any]] = []

    for i in range(body.riders):
        lat, lng = random_point_near(body.near.lat, body.near.lng, body.spread_km, rng)
        lat, lng = _clamp_lat(lat), ((lng + 180) % 360) - 180
        rid = new_id()
        users.append((rid, "rider", f"Eval Rider {i + 1}", lat, lng, None))
        riders.append({"id": rid, "token": create_token(rid, "rider"), "capacity": body.rider_capacity, "lat": lat, "lng": lng})
    for i in range(body.restaurants):
        lat, lng = random_point_near(body.near.lat, body.near.lng, min(body.spread_km, 1.5), rng)
        lat, lng = _clamp_lat(lat), ((lng + 180) % 360) - 180
        uid = new_id()
        users.append((uid, "restaurant", f"Eval Restaurant {i + 1}", lat, lng, DEFAULT_MENU))
        restaurants.append({"id": uid, "token": create_token(uid, "restaurant"), "lat": lat, "lng": lng})
    for i in range(body.customers):
        lat, lng = random_point_near(body.near.lat, body.near.lng, body.spread_km * 1.5, rng)
        lat, lng = _clamp_lat(lat), ((lng + 180) % 360) - 180
        uid = new_id()
        users.append((uid, "customer", f"Eval Customer {i + 1}", lat, lng, None))
        customers.append({"id": uid, "token": create_token(uid, "customer"), "lat": lat, "lng": lng})

    async with db.pool().acquire() as conn, conn.transaction():
        if users:
            await conn.executemany("INSERT INTO users (id, role, name, lat, lng, menu) VALUES ($1, $2, $3, $4, $5, $6)", users)
        if riders:
            await conn.executemany(
                "INSERT INTO riders (id, capacity, last_lat, last_lng, last_seen_at) VALUES ($1, $2, $3, $4, now())",
                [(r["id"], r["capacity"], r["lat"], r["lng"]) for r in riders],
            )

    # Riders start ONLINE at their spawn point (as if they just sent their first ping).
    if riders:
        now_ms = int(time.time() * 1000)
        pipe = redis_client.client().pipeline(transaction=False)
        for r in riders:
            pipe.geoadd(Keys.RIDERS_GEO, (r["lng"], r["lat"], r["id"]))
            pipe.zadd(Keys.RIDERS_LASTSEEN, {r["id"]: now_ms})
            # ts=0: no client reading yet, so the rider's first real ping is never treated as stale (clock skew safe)
            pipe.hset(
                Keys.rider_loc(r["id"]),
                mapping={"lat": r["lat"], "lng": r["lng"], "ts": 0, "server_ts": now_ms, "speed": "", "heading": ""},
            )
        await pipe.execute()

    return {"riders": riders, "restaurants": restaurants, "customers": customers}


@router.get("/invariants", dependencies=[Depends(require_eval_enabled)], responses=error_responses(404))
async def invariants() -> dict[str, Any]:
    """Proof of safety: double assignment / over-capacity / bookkeeping drift checks straight from Postgres."""
    return await check_invariants()
