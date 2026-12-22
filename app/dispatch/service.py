"""Dispatch (M4): offer READY orders to the nearest free rider, one rider at a time.

HOW DOUBLE ASSIGNMENT IS PREVENTED (four layers, any one of them is enough):
  1. Row locks. Every transaction that changes an order or its offers first
     takes `SELECT ... FROM orders WHERE id = $1 FOR UPDATE`, so work on one
     order is serialised. The dispatcher uses SKIP LOCKED so parallel workers
     never wait on (or duplicate) each other.
  2. Conditional UPDATEs (compare-and-set). Accepting is
       UPDATE dispatch_offers SET status='ACCEPTED' WHERE id=$1 AND status='PENDING'
       UPDATE orders SET rider_id=$2 WHERE id=$1 AND status='READY' AND rider_id IS NULL
     If either matches 0 rows the transaction is rolled back.
  3. Partial unique indexes: at most ONE pending and ONE accepted offer per order.
  4. CHECK (slots_used <= capacity) on riders, and slots are only taken with
       UPDATE riders SET slots_used = slots_used + 1 WHERE id=$1 AND slots_used < capacity

ACCEPT AFTER TIMEOUT: an offer is only acceptable while status = 'PENDING' AND
expires_at > clock_timestamp(), checked under the order lock. A late accept is
answered 409 OFFER_EXPIRED; if the worker had not swept it yet we expire it in
that same request, give the rider's slot back and re-queue the order. The
expiry and the accept both go through the order row lock, so exactly one wins.

LOCK ORDER (no deadlocks): orders -> dispatch_offers -> riders, everywhere.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import asyncpg

from app import db
from app.audit import add_order_event
from app.common import is_uuid, iso
from app.config import settings
from app.dispatch.candidates import (
    RankedCandidate,
    eligible_candidates,
    held_orders_for,
    rank_candidates,
    recently_offered_riders,
)
from app.dispatch.queue import clear_offer_timeouts, enqueue_dispatch, schedule_offer_timeout
from app.dispatch.slots import release_rider_slot, reserve_rider_slot
from app.dispatch.surge import count_waiting_orders, surge_factor, surge_level
from app.errors import AppError, conflict
from app.metrics import DISPATCH_ATTEMPTS, OFFER_OUTCOMES, READY_TO_ASSIGNED
from app.orders.serializers import order_to_dict
from app.tracking.publisher import add_rider_order, publish_order_status

log = logging.getLogger("tomato.dispatch")

SYSTEM = "system"
DISPATCHER = "dispatcher"


class Outcome(str, enum.Enum):
    OFFERED = "offered"
    NO_RIDER = "no_rider"
    NOT_DISPATCHABLE = "not_dispatchable"  # not READY, already assigned, or already has a pending offer
    LOCKED = "locked"  # another transaction holds the order right now
    NOT_FOUND = "not_found"


@dataclass(frozen=True)
class DispatchResult:
    outcome: Outcome
    offer_id: str | None = None
    rider_id: str | None = None
    expires_at: datetime | None = None
    surge_factor: float | None = None


# ---------------------------------------------------------------------------------------
# Creating offers
# ---------------------------------------------------------------------------------------


async def _plan(conn: asyncpg.Connection, order: asyncpg.Record, attempt: int) -> tuple[list[RankedCandidate], float, float]:
    """Pick the search radius, find online riders with free slots, and rank them. Returns (ranked, surge, radius)."""
    pickup = (order["pickup_lat"], order["pickup_lng"])
    dropoff = (order["dropoff_lat"], order["dropoff_lng"])
    radius = settings.dispatch_max_radius_km if attempt > 3 else settings.dispatch_radius_km

    recent = await recently_offered_riders(conn, str(order["id"]))
    fresh, everyone = await eligible_candidates(conn, pickup, radius, recent)
    factor = surge_factor(await count_waiting_orders(conn, pickup[0], pickup[1], radius), len(everyone))
    if surge_level(factor) == "high" and radius < settings.dispatch_max_radius_km:
        radius = settings.dispatch_max_radius_km  # demand exceeds supply: look further straight away
        fresh, everyone = await eligible_candidates(conn, pickup, radius, recent)
    # Prefer riders who have not seen this order yet; if everyone nearby already did, ask them again rather than nobody.
    candidates = fresh or everyone

    bonus = settings.batch_bonus_km * (2 if surge_level(factor) == "high" else 1)
    held = await held_orders_for(conn, [c.rider_id for c in candidates if c.slots_used > 0])
    ranked = rank_candidates(
        pickup,
        dropoff,
        candidates,
        held,
        batching_enabled=settings.batching_enabled,
        max_pickup_gap_km=settings.batch_max_pickup_gap_km,
        max_detour_km=settings.batch_max_detour_km,
        bonus_km=bonus,
    )
    return ranked, factor, radius


async def dispatch_order(order_id: str) -> DispatchResult:
    """Offer one READY order to the best available rider. Safe to call any number of times, from any worker."""

    async def _tx() -> DispatchResult:
        async with db.pool().acquire() as conn, conn.transaction():
            order = await conn.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE SKIP LOCKED", order_id)
            if order is None:
                exists = await conn.fetchval("SELECT 1 FROM orders WHERE id = $1", order_id)
                return DispatchResult(Outcome.LOCKED if exists else Outcome.NOT_FOUND)
            if order["status"] != "READY" or order["rider_id"] is not None:
                return DispatchResult(Outcome.NOT_DISPATCHABLE)
            if await conn.fetchval("SELECT 1 FROM dispatch_offers WHERE order_id = $1 AND status = 'PENDING'", order_id):
                return DispatchResult(Outcome.NOT_DISPATCHABLE)

            attempt = order["dispatch_attempts"] + 1
            ranked, factor, radius = await _plan(conn, order, attempt)

            for cand in ranked:
                # Atomic capacity check: only succeeds if the rider still has a free slot.
                if not await reserve_rider_slot(conn, cand.rider_id):
                    continue
                offer = await conn.fetchrow(
                    "INSERT INTO dispatch_offers "
                    "(id, order_id, rider_id, status, attempt, distance_km, score, batched_with, surge_factor, expires_at) "
                    "VALUES (gen_random_uuid(), $1, $2, 'PENDING', $3, $4, $5, $6, $7, clock_timestamp() + make_interval(secs => $8)) "
                    "RETURNING id::text AS id, expires_at",
                    order_id,
                    cand.rider_id,
                    attempt,
                    cand.distance_km,
                    cand.score,
                    cand.batched_with,
                    factor,
                    float(settings.offer_timeout_seconds),
                )
                await conn.execute(
                    "UPDATE orders SET dispatch_attempts = $2, next_dispatch_at = $3::timestamptz + interval '2 seconds' WHERE id = $1",
                    order_id,
                    attempt,
                    offer["expires_at"],
                )
                await add_order_event(
                    conn,
                    order_id,
                    "OFFERED",
                    actor_role=SYSTEM,
                    actor_id=DISPATCHER,
                    data={
                        "offer_id": offer["id"],
                        "rider_id": cand.rider_id,
                        "distance_km": round(cand.distance_km, 3),
                        "attempt": attempt,
                        "batched_with": cand.batched_with,
                        "surge_factor": factor,
                        "radius_km": radius,
                        "expires_at": iso(offer["expires_at"]),
                        # Why this rider: the top of the ranking at decision time (dispatch explainer).
                        "candidates": [
                            {
                                "rider_id": c.rider_id,
                                "distance_km": round(c.distance_km, 3),
                                "score": round(c.score, 3),
                                "batched_with": c.batched_with,
                            }
                            for c in ranked[:5]
                        ],
                    },
                )
                return DispatchResult(Outcome.OFFERED, offer["id"], cand.rider_id, offer["expires_at"], factor)

            # Nobody free nearby: back off briefly; the reconciliation sweep re-queues it.
            delay = min(settings.dispatch_retry_max_seconds, 0.5 * attempt)
            await conn.execute(
                "UPDATE orders SET dispatch_attempts = $2, next_dispatch_at = clock_timestamp() + make_interval(secs => $3) "
                "WHERE id = $1",
                order_id,
                attempt,
                float(delay),
            )
            if attempt == 1 or attempt % 10 == 0:
                await add_order_event(
                    conn,
                    order_id,
                    "DISPATCH_NO_RIDER",
                    actor_role=SYSTEM,
                    actor_id=DISPATCHER,
                    data={"attempt": attempt, "radius_km": radius, "surge_factor": factor, "candidates_seen": len(ranked)},
                )
            return DispatchResult(Outcome.NO_RIDER, surge_factor=factor)

    try:
        result = await db.with_retry(_tx)
    except asyncpg.UniqueViolationError:
        # Defence in depth: the one-pending-offer-per-order index fired. Nothing was written.
        log.warning("duplicate pending offer prevented for order %s", order_id)
        return DispatchResult(Outcome.NOT_DISPATCHABLE)

    DISPATCH_ATTEMPTS.labels(result.outcome.value).inc()
    if result.outcome is Outcome.OFFERED and result.offer_id and result.expires_at:
        await schedule_offer_timeout(result.offer_id, result.expires_at)
        log.info("order %s offered to rider %s (offer %s)", order_id, result.rider_id, result.offer_id)
    return result


# ---------------------------------------------------------------------------------------
# Rider responses: accept / reject
# ---------------------------------------------------------------------------------------


async def _offer_head(rider_id: str, offer_id: str) -> asyncpg.Record:
    """Unlocked read to learn which order the offer belongs to (we must lock the ORDER first)."""
    if not is_uuid(offer_id):
        raise AppError(404, "OFFER_NOT_FOUND", "Offer not found")
    head = await db.pool().fetchrow(
        "SELECT order_id::text AS order_id, rider_id::text AS rider_id FROM dispatch_offers WHERE id = $1", offer_id
    )
    if head is None or head["rider_id"] != str(rider_id):
        raise AppError(404, "OFFER_NOT_FOUND", "Offer not found")  # don't reveal other riders' offers
    return head


async def _lock_order_and_offer(conn: asyncpg.Connection, order_id: str, offer_id: str) -> tuple[asyncpg.Record, asyncpg.Record]:
    order = await conn.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", order_id)
    offer = await conn.fetchrow(
        "SELECT *, expires_at <= clock_timestamp() AS is_expired FROM dispatch_offers WHERE id = $1 FOR UPDATE", offer_id
    )
    return order, offer


def _not_pending(offer: asyncpg.Record) -> AppError:
    if offer["status"] == "EXPIRED":
        return conflict(
            "OFFER_EXPIRED", "This offer has expired and the order has moved on", {"offer_id": str(offer["id"]), "status": "EXPIRED"}
        )
    return conflict("OFFER_NOT_PENDING", f"Offer is already {offer['status']}", {"offer_id": str(offer["id"]), "status": offer["status"]})


async def accept_offer(rider_id: str, offer_id: str) -> dict[str, Any]:
    head = await _offer_head(rider_id, offer_id)
    order_id = head["order_id"]

    async def _tx() -> tuple[str, Any]:
        async with db.pool().acquire() as conn, conn.transaction():
            order, offer = await _lock_order_and_offer(conn, order_id, offer_id)
            if offer["status"] != "PENDING":
                return "not_pending", offer
            if offer["is_expired"]:
                # Late accept: the worker has not swept this offer yet. Expire it now; the late rider loses.
                await conn.execute(
                    "UPDATE dispatch_offers SET status = 'EXPIRED', responded_at = clock_timestamp() WHERE id = $1", offer_id
                )
                await release_rider_slot(conn, rider_id)
                await conn.execute("UPDATE orders SET next_dispatch_at = clock_timestamp() WHERE id = $1", order_id)
                await add_order_event(
                    conn,
                    order_id,
                    "OFFER_EXPIRED",
                    actor_role="rider",
                    actor_id=rider_id,
                    data={"offer_id": offer_id, "rider_id": rider_id, "reason": "accepted_after_timeout"},
                )
                return "expired", offer
            if order["status"] != "READY" or order["rider_id"] is not None:
                await conn.execute(
                    "UPDATE dispatch_offers SET status = 'CANCELLED', responded_at = clock_timestamp() WHERE id = $1", offer_id
                )
                await release_rider_slot(conn, rider_id)
                await add_order_event(
                    conn,
                    order_id,
                    "OFFER_CANCELLED",
                    actor_role=SYSTEM,
                    actor_id=DISPATCHER,
                    data={"offer_id": offer_id, "rider_id": rider_id, "reason": "order_not_available"},
                )
                return "unavailable", order

            # Compare-and-set on both rows. The slot reserved at offer time becomes the active order.
            accepted = await conn.fetchval(
                "UPDATE dispatch_offers SET status = 'ACCEPTED', responded_at = clock_timestamp() "
                "WHERE id = $1 AND status = 'PENDING' RETURNING id",
                offer_id,
            )
            updated = await conn.fetchrow(
                "UPDATE orders SET rider_id = $2, assigned_at = clock_timestamp(), batched_with = $3, "
                "updated_at = clock_timestamp(), version = version + 1 "
                "WHERE id = $1 AND status = 'READY' AND rider_id IS NULL RETURNING *",
                order_id,
                rider_id,
                offer["batched_with"],
            )
            if accepted is None or updated is None:
                raise conflict("ORDER_NOT_AVAILABLE", "Order was taken or changed")  # rolls the transaction back
            await add_order_event(
                conn,
                order_id,
                "ASSIGNED",
                actor_role="rider",
                actor_id=rider_id,
                data={
                    "offer_id": offer_id,
                    "rider_id": rider_id,
                    "batched_with": str(offer["batched_with"]) if offer["batched_with"] else None,
                },
            )
            return "accepted", updated

    outcome, row = await db.with_retry(_tx)
    await clear_offer_timeouts(offer_id)

    if outcome == "not_pending":
        raise _not_pending(row)
    if outcome == "expired":
        await enqueue_dispatch(order_id, "offer_expired")
        raise conflict("OFFER_EXPIRED", "This offer has expired and the order has moved on", {"offer_id": offer_id, "status": "EXPIRED"})
    if outcome == "unavailable":
        raise conflict("ORDER_NOT_AVAILABLE", "This order is no longer available", {"offer_id": offer_id, "order_status": row["status"]})

    OFFER_OUTCOMES.labels("accepted").inc()
    if row["ready_at"] and row["assigned_at"]:
        READY_TO_ASSIGNED.observe((row["assigned_at"] - row["ready_at"]).total_seconds())
    await add_rider_order(rider_id, order_id)
    await publish_order_status(row, "RIDER_ASSIGNED", {"rider_id": rider_id})
    log.info("order %s assigned to rider %s", order_id, rider_id)
    return {"offer_id": offer_id, "order_id": order_id, "status": "ACCEPTED", "order": order_to_dict(row)}


async def reject_offer(rider_id: str, offer_id: str) -> dict[str, Any]:
    head = await _offer_head(rider_id, offer_id)
    order_id = head["order_id"]

    async def _tx() -> asyncpg.Record | None:
        async with db.pool().acquire() as conn, conn.transaction():
            _, offer = await _lock_order_and_offer(conn, order_id, offer_id)
            if offer["status"] != "PENDING":
                return offer
            await conn.execute("UPDATE dispatch_offers SET status = 'REJECTED', responded_at = clock_timestamp() WHERE id = $1", offer_id)
            await release_rider_slot(conn, rider_id)
            await conn.execute(
                "UPDATE orders SET next_dispatch_at = clock_timestamp() WHERE id = $1 AND status = 'READY' AND rider_id IS NULL",
                order_id,
            )
            await add_order_event(
                conn, order_id, "OFFER_REJECTED", actor_role="rider", actor_id=rider_id, data={"offer_id": offer_id, "rider_id": rider_id}
            )
            return None

    not_pending = await db.with_retry(_tx)
    if not_pending is not None:
        raise _not_pending(not_pending)
    OFFER_OUTCOMES.labels("rejected").inc()
    await clear_offer_timeouts(offer_id)
    await enqueue_dispatch(order_id, "offer_rejected")
    return {"offer_id": offer_id, "order_id": order_id, "status": "REJECTED"}


# ---------------------------------------------------------------------------------------
# Expiry (called by the worker)
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ExpireResult:
    status: str  # "expired" | "not_due" | "not_pending" | "not_found"
    expires_at: datetime | None = None


async def expire_offer(offer_id: str, *, force: bool = False, reason: str = "timeout") -> ExpireResult:
    """Expire a PENDING offer whose time is up (or immediately with force=True, e.g. the rider went offline)."""
    head = await db.pool().fetchrow("SELECT order_id::text AS order_id FROM dispatch_offers WHERE id = $1", offer_id)
    if head is None:
        return ExpireResult("not_found")
    order_id = head["order_id"]

    async def _tx() -> ExpireResult:
        async with db.pool().acquire() as conn, conn.transaction():
            await conn.execute("SELECT 1 FROM orders WHERE id = $1 FOR UPDATE", order_id)
            row = await conn.fetchrow(
                "UPDATE dispatch_offers SET status = 'EXPIRED', responded_at = clock_timestamp() "
                "WHERE id = $1 AND status = 'PENDING' AND ($2 OR expires_at <= clock_timestamp()) "
                "RETURNING rider_id::text AS rider_id",
                offer_id,
                force,
            )
            if row is None:
                current = await conn.fetchrow("SELECT status, expires_at FROM dispatch_offers WHERE id = $1", offer_id)
                if current is not None and current["status"] == "PENDING":
                    return ExpireResult("not_due", current["expires_at"])
                return ExpireResult("not_pending")
            await release_rider_slot(conn, row["rider_id"])
            await conn.execute(
                "UPDATE orders SET next_dispatch_at = clock_timestamp() WHERE id = $1 AND status = 'READY' AND rider_id IS NULL",
                order_id,
            )
            await add_order_event(
                conn,
                order_id,
                "OFFER_EXPIRED",
                actor_role=SYSTEM,
                actor_id=DISPATCHER,
                data={"offer_id": offer_id, "rider_id": row["rider_id"], "reason": reason},
            )
            return ExpireResult("expired")

    result = await db.with_retry(_tx)
    if result.status == "expired":
        OFFER_OUTCOMES.labels("expired").inc()
        await clear_offer_timeouts(offer_id)
        await enqueue_dispatch(order_id, f"offer_{reason}")
        log.info("offer %s for order %s expired (%s)", offer_id, order_id, reason)
    return result


async def expire_offers_of_riders(rider_ids: list[str], reason: str = "rider_offline") -> int:
    """Riders who went offline cannot answer: move their pending offers on immediately."""
    if not rider_ids:
        return 0
    rows = await db.pool().fetch(
        "SELECT id::text AS id FROM dispatch_offers WHERE rider_id = ANY($1::uuid[]) AND status = 'PENDING'", rider_ids
    )
    expired = 0
    for r in rows:
        try:
            if (await expire_offer(r["id"], force=True, reason=reason)).status == "expired":
                expired += 1
        except Exception:
            log.exception("failed to expire offer %s of an offline rider", r["id"])
    return expired
