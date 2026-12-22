from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.errors import AppError
from app.orders.schemas import OrderCreateIn, OrderItemIn, StatusUpdateIn, price_items
from app.orders.service import request_fingerprint, validate_idempotency_key

RID = "6f1c2d1e-8a0b-4c1d-9e3f-0a1b2c3d4e5f"
MENU = [{"id": "m1", "name": "Margherita Pizza", "price": 249.0}, {"id": "m5", "name": "Cold Coffee", "price": 99.0}]


def test_canonical_body():
    body = OrderCreateIn.model_validate(
        {
            "restaurant_id": RID,
            "items": [{"name": "Pizza", "quantity": 2, "unit_price": 100}],
            "dropoff": {"lat": 12.9, "lng": 77.6},
        }
    )
    assert body.items[0].quantity == 2 and body.items[0].unit_price == Decimal("100")
    assert body.dropoff.lat == 12.9


def test_item_aliases():
    item = OrderItemIn.model_validate({"item_name": "Dosa", "qty": 3, "price": "119.5", "menu_item_id": 7})
    assert item.name == "Dosa" and item.quantity == 3 and item.unit_price == Decimal("119.5") and item.item_id == "7"
    assert OrderItemIn.model_validate({"title": "X", "count": 2, "amount": 5}).quantity == 2


def test_quantity_defaults_to_one():
    assert OrderItemIn.model_validate({"name": "Tea", "price": 10}).quantity == 1


@pytest.mark.parametrize("bad", [{"name": "x", "quantity": 0}, {"name": "x", "quantity": 101}, {"name": "x", "price": -1}, {"quantity": 1}])
def test_item_validation(bad):
    with pytest.raises(ValidationError):
        OrderItemIn.model_validate(bad)


@pytest.mark.parametrize("drop_key", ["delivery_location", "dropoff", "delivery", "address", "drop"])
def test_dropoff_object_aliases(drop_key):
    body = OrderCreateIn.model_validate(
        {"restaurantId": RID, "items": [{"name": "a", "price": 1}], drop_key: {"latitude": 10, "longitude": 20}}
    )
    assert body.restaurant_id == RID and (body.dropoff.lat, body.dropoff.lng) == (10, 20)


def test_dropoff_flat_fields():
    body = OrderCreateIn.model_validate(
        {"restaurant_id": RID, "items": [{"name": "a", "price": 1}], "delivery_lat": 1.5, "delivery_lng": 2.5}
    )
    assert (body.dropoff.lat, body.dropoff.lng) == (1.5, 2.5)


def test_dropoff_optional():
    assert OrderCreateIn.model_validate({"restaurant_id": RID, "items": [{"name": "a", "price": 1}]}).dropoff is None


def test_dropoff_out_of_range():
    with pytest.raises(ValidationError):
        OrderCreateIn.model_validate({"restaurant_id": RID, "items": [{"name": "a", "price": 1}], "dropoff": {"lat": 100, "lng": 0}})


def test_total_only_becomes_single_item():
    body = OrderCreateIn.model_validate({"restaurant_id": RID, "total": 300})
    assert len(body.items) == 1 and body.items[0].unit_price == Decimal("300")


def test_items_required():
    with pytest.raises(ValidationError):
        OrderCreateIn.model_validate({"restaurant_id": RID})
    with pytest.raises(ValidationError):
        OrderCreateIn.model_validate({"restaurant_id": RID, "items": []})


def test_restaurant_object_alias():
    assert OrderCreateIn.model_validate({"restaurant": {"id": RID}, "items": [{"name": "a", "price": 1}]}).restaurant_id == RID


def test_price_items_explicit_prices_and_total():
    items = [
        OrderItemIn.model_validate(i)
        for i in ({"name": "Pizza", "quantity": 1, "price": 249}, {"name": "Coffee", "quantity": 2, "price": 99})
    ]
    lines, subtotal = price_items(items, None)
    assert subtotal == Decimal("447.00")
    assert [line["line_total"] for line in lines] == [249.0, 198.0]


def test_price_items_menu_lookup_by_id_and_name():
    items = [OrderItemIn.model_validate({"item_id": "m1"}), OrderItemIn.model_validate({"name": "cold coffee", "qty": 2})]
    lines, subtotal = price_items(items, MENU)
    assert subtotal == Decimal("447.00")
    assert lines[0]["name"] == "Margherita Pizza"


def test_price_items_missing_price():
    with pytest.raises(AppError) as exc:
        price_items([OrderItemIn.model_validate({"name": "Unknown"})], MENU)
    assert exc.value.status_code == 422 and exc.value.code == "ITEM_PRICE_REQUIRED"


def test_unpriced_items_with_client_total_are_accepted():
    body = OrderCreateIn.model_validate({"restaurant_id": RID, "items": [{"name": "Burger", "quantity": 1}], "total": 250})
    assert body.total == Decimal("250")
    lines, subtotal = price_items(body.items, MENU, body.total)
    assert subtotal == Decimal("250.00")
    assert lines[0]["unit_price"] is None and lines[0]["line_total"] is None


def test_mixed_priced_and_unpriced_uses_client_total():
    items = [OrderItemIn.model_validate({"item_id": "m1"}), OrderItemIn.model_validate({"name": "Secret special"})]
    lines, subtotal = price_items(items, MENU, Decimal("400"))
    assert subtotal == Decimal("400.00")
    assert lines[0]["unit_price"] == 249.0 and lines[1]["unit_price"] is None


def test_client_total_ignored_when_everything_is_priced():
    body = OrderCreateIn.model_validate({"restaurant_id": RID, "items": [{"name": "Pizza", "price": 249}], "amount": 1})
    assert body.total == Decimal("1")
    _, subtotal = price_items(body.items, MENU, body.total)
    assert subtotal == Decimal("249.00")


@pytest.mark.parametrize("total", [None, 0])
def test_unpriced_without_usable_total_rejected(total):
    with pytest.raises(AppError) as exc:
        price_items([OrderItemIn.model_validate({"name": "Burger"})], MENU, None if total is None else Decimal(total))
    assert exc.value.status_code == 422 and exc.value.code == "ITEM_PRICE_REQUIRED"


def test_negative_client_total_rejected():
    with pytest.raises(ValidationError):
        OrderCreateIn.model_validate({"restaurant_id": RID, "items": [{"name": "Burger"}], "total": -5})


def test_price_rounding():
    lines, subtotal = price_items([OrderItemIn.model_validate({"name": "x", "qty": 3, "price": 0.333})], None)
    assert subtotal == Decimal("0.99")


def test_status_update_aliases():
    assert StatusUpdateIn.model_validate({"new_status": "READY"}).status == "READY"


def test_fingerprint_is_order_independent():
    assert request_fingerprint({"a": 1, "b": [1, 2]}) == request_fingerprint({"b": [1, 2], "a": 1})
    assert request_fingerprint({"a": 1}) != request_fingerprint({"a": 2})


def test_idempotency_key_validation():
    assert validate_idempotency_key(" abc ") == "abc"
    for bad in (None, "", "   "):
        with pytest.raises(AppError) as exc:
            validate_idempotency_key(bad)
        assert exc.value.status_code == 400 and exc.value.code == "IDEMPOTENCY_KEY_REQUIRED"
    with pytest.raises(AppError):
        validate_idempotency_key("x" * 201)
