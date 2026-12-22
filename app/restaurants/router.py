"""Restaurant catalogue: browse restaurants and menus; a restaurant manages its own menu."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app import db
from app.common import is_uuid, new_id
from app.errors import error_responses, not_found
from app.geo import bounding_box, haversine_km
from app.ratelimit import rate_limit
from app.security import Principal, ensure_self_or_admin, get_principal, require_roles

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"], dependencies=[rate_limit("api")])


class MenuItemIn(BaseModel):
    id: str | None = Field(default=None, min_length=1, max_length=64, description="Keep it to update a dish; omit it for a new one")
    name: str = Field(min_length=1, max_length=120)
    price: float = Field(ge=0, le=100_000, allow_inf_nan=False)


class MenuIn(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {"items": [{"name": "Masala Dosa", "price": 119}]}})

    items: list[MenuItemIn] = Field(max_length=100)

    @model_validator(mode="after")
    def _unique(self) -> MenuIn:
        """Orders look prices up by item id or by name, so both must be unambiguous."""
        names = [item.name.strip().lower() for item in self.items]
        ids = [item.id for item in self.items if item.id]
        if "" in names:
            raise ValueError("dish names cannot be blank")
        if len(set(names)) != len(names) or len(set(ids)) != len(ids):
            raise ValueError("dish names and ids must be unique")
        return self


def _restaurant(row: Any, distance_km: float | None = None) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "lat": row["lat"],
        "lng": row["lng"],
        "menu": row["menu"] or [],
        "distance_km": None if distance_km is None else round(distance_km, 3),
    }


@router.get("", summary="List restaurants, nearest first when lat/lng are given", responses=error_responses(401, 422))
async def list_restaurants(
    lat: float | None = Query(None, ge=-90, le=90),
    lng: float | None = Query(None, ge=-180, le=180),
    radius_km: float = Query(10.0, gt=0, le=50),
    limit: int = Query(50, ge=1, le=200),
    _: Principal = Depends(get_principal),
) -> dict[str, Any]:
    if lat is None or lng is None:
        rows = await db.pool().fetch(
            "SELECT id, name, lat, lng, menu FROM users WHERE role = 'restaurant' ORDER BY created_at DESC LIMIT $1", limit
        )
        return {"restaurants": [_restaurant(r) for r in rows]}

    # Cheap bounding-box prefilter in SQL, exact distance + sort in Python.
    min_lat, max_lat, min_lng, max_lng = bounding_box(lat, lng, radius_km)
    rows = await db.pool().fetch(
        "SELECT id, name, lat, lng, menu FROM users WHERE role = 'restaurant' "
        "AND lat BETWEEN $1 AND $2 AND lng BETWEEN $3 AND $4 LIMIT 2000",
        min_lat,
        max_lat,
        min_lng,
        max_lng,
    )
    with_distance = [(haversine_km(lat, lng, r["lat"], r["lng"]), r) for r in rows]
    nearby = sorted((item for item in with_distance if item[0] <= radius_km), key=lambda item: item[0])[:limit]
    return {"restaurants": [_restaurant(r, d) for d, r in nearby]}


@router.get("/{restaurant_id}", summary="One restaurant with its menu", responses=error_responses(401, 404))
async def get_restaurant(restaurant_id: str, _: Principal = Depends(get_principal)) -> dict[str, Any]:
    if not is_uuid(restaurant_id):
        raise not_found("restaurant")
    row = await db.pool().fetchrow("SELECT id, name, lat, lng, menu FROM users WHERE id = $1 AND role = 'restaurant'", restaurant_id)
    if row is None:
        raise not_found("restaurant")
    return _restaurant(row)


@router.put("/{restaurant_id}/menu", summary="Replace the restaurant's menu", responses=error_responses(401, 403, 404, 422))
async def replace_menu(
    restaurant_id: str, body: MenuIn, principal: Principal = Depends(require_roles("restaurant", "admin"))
) -> dict[str, Any]:
    """Existing orders are unaffected: an order stores its own copy of names and prices."""
    if not is_uuid(restaurant_id):
        raise not_found("restaurant")
    ensure_self_or_admin(principal, restaurant_id)
    menu = [{"id": item.id or new_id(), "name": item.name.strip(), "price": round(item.price, 2)} for item in body.items]
    row = await db.pool().fetchrow(
        "UPDATE users SET menu = $2 WHERE id = $1 AND role = 'restaurant' RETURNING id, name, lat, lng, menu", restaurant_id, menu
    )
    if row is None:
        raise not_found("restaurant")
    return _restaurant(row)
