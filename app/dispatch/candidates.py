"""Finding and ranking riders for an order.

`rank_candidates` is a pure function (no I/O) so the matching policy is easy to
unit-test and to explain:

  score = straight-line km from rider to the restaurant        (nearest first)
          - batch bonus if the rider can carry this order on    (bonus: batching)
            the route of an order they already hold

The I/O helpers gather the inputs: Redis GEOSEARCH for nearby riders, Redis
ZMSCORE for "is online", Postgres for capacity and current loads.
"""

from __future__ import annotations

from dataclasses import dataclass

import asyncpg

from app import redis_client
from app.geo import haversine_km
from app.redis_client import Keys
from app.riders.location import online_rider_ids

LatLng = tuple[float, float]

# Progressive GEOSEARCH: look at the 50 nearest first (cheap, almost always enough); if none of them is
# eligible (offline, full or already asked), widen to 500, then to everyone inside the radius. Without this,
# 50 full riders near a busy restaurant would hide free riders further out but still inside the radius.
SEARCH_COUNTS: tuple[int | None, ...] = (50, 500, None)
RECENT_OFFER_COOLDOWN_SECONDS = 120


@dataclass(frozen=True)
class Candidate:
    rider_id: str
    distance_km: float  # straight line rider -> restaurant
    capacity: int
    slots_used: int


@dataclass(frozen=True)
class HeldOrder:
    """An order a rider already holds and has not picked up yet (status READY, rider assigned)."""

    order_id: str
    pickup: LatLng
    dropoff: LatLng


@dataclass(frozen=True)
class RankedCandidate:
    rider_id: str
    distance_km: float
    score: float
    batched_with: str | None


def _km(a: LatLng, b: LatLng) -> float:
    return haversine_km(a[0], a[1], b[0], b[1])


def batch_detour_km(held: HeldOrder, pickup: LatLng, dropoff: LatLng) -> float:
    """Extra km the rider rides if they also carry the new order.

    Original route:  held.pickup -> held.dropoff
    Combined route:  held.pickup -> new pickup -> best order of the two drop-offs
    """
    original = _km(held.pickup, held.dropoff)
    to_new_pickup = _km(held.pickup, pickup)
    held_drop_first = _km(pickup, held.dropoff) + _km(held.dropoff, dropoff)
    new_drop_first = _km(pickup, dropoff) + _km(dropoff, held.dropoff)
    return to_new_pickup + min(held_drop_first, new_drop_first) - original


def rank_candidates(
    pickup: LatLng,
    dropoff: LatLng,
    candidates: list[Candidate],
    held_orders: dict[str, list[HeldOrder]],
    *,
    batching_enabled: bool,
    max_pickup_gap_km: float,
    max_detour_km: float,
    bonus_km: float,
) -> list[RankedCandidate]:
    """Order riders best-first. Riders with no free slot are dropped here (and re-checked atomically in SQL)."""
    ranked: list[RankedCandidate] = []
    for cand in candidates:
        if cand.slots_used >= cand.capacity:
            continue
        score = cand.distance_km
        batched_with: str | None = None
        if batching_enabled:
            best_detour: float | None = None
            for held in held_orders.get(cand.rider_id, []):
                if _km(held.pickup, pickup) > max_pickup_gap_km:
                    continue
                detour = batch_detour_km(held, pickup, dropoff)
                if detour <= max_detour_km and (best_detour is None or detour < best_detour):
                    best_detour, batched_with = detour, held.order_id
            if batched_with is not None:
                score -= bonus_km
        ranked.append(RankedCandidate(cand.rider_id, cand.distance_km, score, batched_with))
    ranked.sort(key=lambda c: (c.score, c.distance_km, c.rider_id))
    return ranked


# --- I/O: gather inputs ---------------------------------------------------------------


async def nearby_online_riders(pickup: LatLng, radius_km: float, count: int | None = 50) -> tuple[list[tuple[str, float]], bool]:
    """Riders near the pickup from the Redis GEO index, nearest first, keeping only riders inside the online window.

    Returns ([(rider_id, km)], exhaustive). `exhaustive` is False when COUNT cut the result short,
    i.e. there may be more riders inside the radius.
    """
    hits = await redis_client.client().geosearch(
        Keys.RIDERS_GEO,
        longitude=pickup[1],
        latitude=pickup[0],
        radius=radius_km,
        unit="km",
        sort="ASC",
        count=count,
        withdist=True,
    )
    exhaustive = count is None or len(hits) < count
    nearby = [(str(member), float(dist)) for member, dist in hits]
    online = await online_rider_ids([rid for rid, _ in nearby])
    return [(rid, km) for rid, km in nearby if rid in online], exhaustive


async def eligible_candidates(
    conn: asyncpg.Connection, pickup: LatLng, radius_km: float, recently_offered: set[str]
) -> tuple[list[Candidate], list[Candidate]]:
    """(fresh, all): online riders with a free slot inside the radius; `fresh` excludes riders recently asked.

    Widens the GEOSEARCH (SEARCH_COUNTS) until a fresh candidate appears or the whole radius was searched.
    """
    fresh: list[Candidate] = []
    candidates: list[Candidate] = []
    for count in SEARCH_COUNTS:
        nearby, exhaustive = await nearby_online_riders(pickup, radius_km, count)
        candidates = await load_candidates(conn, nearby)
        fresh = [c for c in candidates if c.rider_id not in recently_offered]
        if fresh or exhaustive:
            break
    return fresh, candidates


async def load_candidates(conn: asyncpg.Connection, nearby: list[tuple[str, float]]) -> list[Candidate]:
    """Attach capacity/load from Postgres; riders without a free slot are filtered out."""
    if not nearby:
        return []
    rows = await conn.fetch(
        "SELECT id::text AS id, capacity, slots_used FROM riders WHERE id = ANY($1::uuid[]) AND slots_used < capacity",
        [rid for rid, _ in nearby],
    )
    loads = {r["id"]: r for r in rows}
    return [Candidate(rid, km, loads[rid]["capacity"], loads[rid]["slots_used"]) for rid, km in nearby if rid in loads]


async def recently_offered_riders(conn: asyncpg.Connection, order_id: str) -> set[str]:
    """Riders who already saw this order recently (they rejected it or let it expire)."""
    rows = await conn.fetch(
        "SELECT DISTINCT rider_id::text AS rider_id FROM dispatch_offers "
        "WHERE order_id = $1 AND created_at > clock_timestamp() - make_interval(secs => $2)",
        order_id,
        float(RECENT_OFFER_COOLDOWN_SECONDS),
    )
    return {r["rider_id"] for r in rows}


async def held_orders_for(conn: asyncpg.Connection, rider_ids: list[str]) -> dict[str, list[HeldOrder]]:
    """Orders these riders hold but have not picked up yet (input for batching)."""
    if not rider_ids:
        return {}
    rows = await conn.fetch(
        "SELECT id::text AS id, rider_id::text AS rider_id, pickup_lat, pickup_lng, dropoff_lat, dropoff_lng "
        "FROM orders WHERE rider_id = ANY($1::uuid[]) AND status = 'READY'",
        rider_ids,
    )
    held: dict[str, list[HeldOrder]] = {}
    for r in rows:
        held.setdefault(r["rider_id"], []).append(
            HeldOrder(r["id"], (r["pickup_lat"], r["pickup_lng"]), (r["dropoff_lat"], r["dropoff_lng"]))
        )
    return held
