"""Request models for the order API.

Input is parsed leniently (common field-name aliases are accepted so different
clients "just work"), but the business rules applied afterwards are strict.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.errors import unprocessable

CENT = Decimal("0.01")


def _first(data: dict[str, Any], *names: str) -> Any:
    """Value of the first alias present (and not None) in `data`."""
    for name in names:
        if data.get(name) is not None:
            return data[name]
    return None


class LatLng(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {"lat": _first(data, "lat", "latitude"), "lng": _first(data, "lng", "lon", "long", "longitude")}
        return data


class OrderItemIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    item_id: str | None = Field(default=None, max_length=100, description="Menu item id (price is looked up if not given)")
    quantity: int = Field(default=1, ge=1, le=100)
    unit_price: Decimal | None = Field(default=None, ge=0, le=1_000_000, description="Price per unit (alias: price)")

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        quantity = _first(data, "quantity", "qty", "count")
        item_id = _first(data, "item_id", "menu_item_id", "id")
        return {
            "name": _first(data, "name", "item_name", "title"),
            "item_id": None if item_id is None else str(item_id),
            "quantity": 1 if quantity is None else quantity,
            "unit_price": _first(data, "unit_price", "price", "amount"),
        }

    @model_validator(mode="after")
    def _needs_name_or_id(self) -> OrderItemIn:
        if not self.name and not self.item_id:
            raise ValueError("each item needs a name or an item_id")
        return self


class OrderCreateIn(BaseModel):
    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={
            "example": {
                "restaurant_id": "6f1c2d1e-8a0b-4c1d-9e3f-0a1b2c3d4e5f",
                "items": [{"name": "Margherita Pizza", "quantity": 1, "price": 249}, {"name": "Cold Coffee", "quantity": 2, "price": 99}],
                "delivery_location": {"lat": 12.9352, "lng": 77.6245},
                "notes": "Ring the bell",
            }
        },
    )

    restaurant_id: str = Field(min_length=1, max_length=100)
    items: list[OrderItemIn] = Field(min_length=1, max_length=50)
    dropoff: LatLng | None = Field(
        default=None,
        description="Delivery point (aliases: delivery_location, delivery, address, drop). Defaults to the customer's saved location.",
    )
    prep_minutes: float | None = Field(default=None, ge=1, le=120)
    notes: str | None = Field(default=None, max_length=500)
    total: Decimal | None = Field(
        default=None,
        ge=0,
        le=1_000_000,
        description=(
            "Optional client total (alias: amount). Only used when some items have no price and are not on the menu; "
            "whenever every item is priced the server-computed total wins (client totals are never trusted)."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        restaurant = _first(data, "restaurant_id", "restaurantId", "restaurant")
        if isinstance(restaurant, dict):
            restaurant = restaurant.get("id")
        out["restaurant_id"] = None if restaurant is None else str(restaurant)

        total = _first(data, "total", "amount")
        out["total"] = total
        if not data.get("items") and total is not None:
            out["items"] = [{"name": "Custom order", "quantity": 1, "unit_price": total}]

        drop = _first(data, "dropoff", "delivery_location", "delivery", "address", "drop", "dropoff_location")
        if isinstance(drop, dict):
            out["dropoff"] = drop
        else:
            lat = _first(data, "delivery_lat", "dropoff_lat", "drop_lat")
            lng = _first(data, "delivery_lng", "dropoff_lng", "drop_lng", "delivery_lon", "dropoff_lon")
            out["dropoff"] = {"lat": lat, "lng": lng} if lat is not None or lng is not None else None
        return out


class StatusUpdateIn(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {"status": "ACCEPTED"}})

    status: str = Field(min_length=1, max_length=40, description="Target status: ACCEPTED, READY, PICKED_UP, DELIVERED or CANCELLED")
    reason: str | None = Field(default=None, max_length=300)

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("status") is None:
            return {**data, "status": _first(data, "new_status", "to", "state")}
        return data


def price_items(
    items: list[OrderItemIn],
    menu: list[dict[str, Any]] | None,
    client_total: Decimal | None = None,
) -> tuple[list[dict[str, Any]], Decimal]:
    """Resolve unit prices (explicit price, else restaurant menu by id/name) and compute the subtotal.

    Returns (lines, subtotal).
      * Every line priced -> subtotal = sum of line totals; any client total is ignored.
      * Some line unpriced and client_total > 0 -> accepted; unpriced lines keep unit_price/line_total
        = None and subtotal = client_total (the only number we have for those lines).
      * Some line unpriced and no usable client_total -> 422 ITEM_PRICE_REQUIRED.
    """
    by_id = {str(m.get("id")): m for m in (menu or []) if m.get("id") is not None}
    by_name = {str(m.get("name", "")).strip().lower(): m for m in (menu or []) if m.get("name")}
    lines: list[dict[str, Any]] = []
    computed = Decimal("0")
    first_unpriced: int | None = None
    for index, item in enumerate(items):
        unit_price = item.unit_price
        name = item.name
        if unit_price is None:
            match = (by_id.get(item.item_id) if item.item_id else None) or (by_name.get(name.strip().lower()) if name else None)
            if match is not None and match.get("price") is not None:
                unit_price = Decimal(str(match["price"]))
                name = name or match.get("name")
        line: dict[str, Any] = {"name": name or f"Item {item.item_id}", "item_id": item.item_id, "quantity": item.quantity}
        if unit_price is None:
            first_unpriced = index if first_unpriced is None else first_unpriced
            line.update(unit_price=None, line_total=None)
        else:
            unit_price = Decimal(unit_price).quantize(CENT, rounding=ROUND_HALF_UP)
            line_total = (unit_price * item.quantity).quantize(CENT, rounding=ROUND_HALF_UP)
            computed += line_total
            line.update(unit_price=float(unit_price), line_total=float(line_total))
        lines.append(line)

    if first_unpriced is None:
        return lines, computed.quantize(CENT, rounding=ROUND_HALF_UP)
    if client_total is not None and client_total > 0:
        return lines, Decimal(client_total).quantize(CENT, rounding=ROUND_HALF_UP)
    unpriced = items[first_unpriced]
    raise unprocessable(
        "ITEM_PRICE_REQUIRED",
        f"Item {first_unpriced + 1} has no price and is not on the restaurant's menu (send a price or a top-level total)",
        {"item_index": first_unpriced, "name": unpriced.name, "item_id": unpriced.item_id},
    )
