"""Payment webhook: signature, replay protection, idempotency, business rules."""

import asyncio
import json
import time
import uuid

import pytest

from tests.helpers import (
    auth,
    create_actors,
    create_order,
    get_order,
    payment_event,
    send_webhook,
    set_status,
    sign,
)

pytestmark = pytest.mark.integration


async def _order(api, customers=1):
    a = await create_actors(api, restaurants=1, customers=customers)
    resp = await create_order(api, a["customers"][0], a["restaurants"][0])
    assert resp.status_code == 201, resp.text
    return a, resp.json()


async def _payment_status(api, a, order):
    return (await get_order(api, order["id"], a["customers"][0]))["payment_status"]


async def test_valid_webhook_marks_paid(api):
    a, order = await _order(api)
    resp = await send_webhook(api, payment_event(order, "evt_ok_" + uuid.uuid4().hex))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["received"] is True and body["duplicate"] is False and body["outcome"] == "applied"
    assert body["payment_status"] == "PAID" and body["order_id"] == order["id"]
    assert await _payment_status(api, a, order) == "PAID"


async def test_forged_signature_rejected(api):
    a, order = await _order(api)
    raw = json.dumps(payment_event(order)).encode()
    forged = f"t={int(time.time())},v1={'ab' * 32}"
    resp = await api.post("/api/payments/webhook", content=raw, headers={"X-Signature": forged, "Content-Type": "application/json"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "SIGNATURE_INVALID"
    assert await _payment_status(api, a, order) == "PENDING"


async def test_wrong_secret_rejected(api):
    a, order = await _order(api)
    resp = await send_webhook(api, payment_event(order), secret="whsec_attacker")
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "SIGNATURE_INVALID"
    assert await _payment_status(api, a, order) == "PENDING"


async def test_tampered_body_rejected(api):
    a, order = await _order(api)
    original = json.dumps(payment_event(order, amount=1)).encode()
    tampered = json.dumps(payment_event(order)).encode()
    resp = await api.post(
        "/api/payments/webhook", content=tampered, headers={"X-Signature": sign(original), "Content-Type": "application/json"}
    )
    assert resp.status_code == 401
    assert await _payment_status(api, a, order) == "PENDING"


async def test_stale_replayed_webhook_rejected(api):
    a, order = await _order(api)
    resp = await send_webhook(api, payment_event(order), t=int(time.time()) - 3600)
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "SIGNATURE_TIMESTAMP_OUT_OF_TOLERANCE"
    resp = await send_webhook(api, payment_event(order), t=int(time.time()) + 3600)
    assert resp.status_code == 401
    assert await _payment_status(api, a, order) == "PENDING"


async def test_missing_and_malformed_signature(api):
    a, order = await _order(api)
    raw = json.dumps(payment_event(order)).encode()
    resp = await api.post("/api/payments/webhook", content=raw, headers={"Content-Type": "application/json"})
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "SIGNATURE_MISSING"
    resp = await api.post("/api/payments/webhook", content=raw, headers={"X-Signature": "garbage", "Content-Type": "application/json"})
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "SIGNATURE_MALFORMED"


async def test_exact_replay_rejected_redelivery_is_idempotent(api):
    a, order = await _order(api)
    event = payment_event(order, "evt_dup_" + uuid.uuid4().hex)
    raw = json.dumps(event).encode()
    headers = {"X-Signature": sign(raw), "Content-Type": "application/json"}
    first = await api.post("/api/payments/webhook", content=raw, headers=headers)
    assert first.status_code == 200 and first.json()["duplicate"] is False

    # Byte-identical replay of the captured request (same t, same v1) -> rejected.
    replay = await api.post("/api/payments/webhook", content=raw, headers=headers)
    assert replay.status_code == 409, replay.text
    err = replay.json()["error"]
    assert err["code"] == "WEBHOOK_REPLAYED"
    assert err["details"] == {"event_id": event["id"], "original_outcome": "applied"}

    # Provider re-delivery: same event, re-signed with a different timestamp -> acknowledged, not re-applied.
    redelivery = await send_webhook(api, event, t=int(time.time()) - 7)
    assert redelivery.status_code == 200, redelivery.text
    assert redelivery.json()["duplicate"] is True and redelivery.json()["payment_status"] == "PAID"

    timeline = (await get_order(api, order["id"], a["customers"][0]))["timeline"]
    assert sum(1 for e in timeline if e["type"] == "PAYMENT_SUCCEEDED") == 1


async def test_concurrent_redeliveries_apply_once(api):
    a, order = await _order(api)
    event = payment_event(order, "evt_race_" + uuid.uuid4().hex)
    now = int(time.time())
    results = await asyncio.gather(*[send_webhook(api, event, t=now - i) for i in range(6)])  # 6 distinct signatures
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert sum(1 for r in results if r.json()["duplicate"] is False) == 1
    timeline = (await get_order(api, order["id"], a["customers"][0]))["timeline"]
    assert sum(1 for e in timeline if e["type"] == "PAYMENT_SUCCEEDED") == 1


async def test_concurrent_exact_replays_apply_once(api):
    a, order = await _order(api)
    raw = json.dumps(payment_event(order)).encode()
    headers = {"X-Signature": sign(raw), "Content-Type": "application/json"}
    results = await asyncio.gather(*[api.post("/api/payments/webhook", content=raw, headers=headers) for _ in range(6)])
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409, 409, 409, 409, 409], codes
    timeline = (await get_order(api, order["id"], a["customers"][0]))["timeline"]
    assert sum(1 for e in timeline if e["type"] == "PAYMENT_SUCCEEDED") == 1


async def test_second_distinct_payment_is_not_reapplied(api):
    a, order = await _order(api)
    assert (await send_webhook(api, payment_event(order))).json()["outcome"] == "applied"
    again = await send_webhook(api, payment_event(order))
    assert again.status_code == 200 and again.json()["outcome"] == "duplicate_payment"


async def test_amount_mismatch_rejected_but_recorded(api):
    a, order = await _order(api)
    event = payment_event(order, "evt_short_" + uuid.uuid4().hex, amount=1.0)
    raw = json.dumps(event).encode()
    headers = {"X-Signature": sign(raw), "Content-Type": "application/json"}
    resp = await api.post("/api/payments/webhook", content=raw, headers=headers)
    assert resp.status_code == 422, resp.text
    err = resp.json()["error"]
    assert err["code"] == "PAYMENT_AMOUNT_MISMATCH"
    assert err["details"]["expected_total"] == order["total"] and err["details"]["amount"] == 1.0
    assert await _payment_status(api, a, order) == "PENDING"
    assert (await set_status(api, order["id"], a["restaurants"][0], "ACCEPTED")).status_code == 409
    timeline = (await get_order(api, order["id"], a["customers"][0]))["timeline"]
    assert [e["type"] for e in timeline].count("PAYMENT_AMOUNT_MISMATCH") == 1  # committed despite the 422

    redelivery = await send_webhook(api, event, t=int(time.time()) - 3)
    assert redelivery.status_code == 422 and redelivery.json()["error"]["code"] == "PAYMENT_AMOUNT_MISMATCH"
    replay = await api.post("/api/payments/webhook", content=raw, headers=headers)
    assert replay.status_code == 409 and replay.json()["error"]["details"]["original_outcome"] == "amount_mismatch"
    timeline = (await get_order(api, order["id"], a["customers"][0]))["timeline"]
    assert [e["type"] for e in timeline].count("PAYMENT_AMOUNT_MISMATCH") == 1  # not re-processed


async def test_amount_units_accepted(api):
    a, order = await _order(api)

    resp = await send_webhook(api, payment_event(order, amount=order["total"] * 100))  # paise
    assert resp.json()["outcome"] == "applied"
    assert await _payment_status(api, a, order) == "PAID"

    a2, order2 = await _order(api)
    resp = await send_webhook(api, payment_event(order2, amount=f"{order2['total']:.2f}"))  # numeric string
    assert resp.json()["outcome"] == "applied"

    a3, order3 = await _order(api)
    event = {"id": f"evt_{uuid.uuid4().hex}", "type": "payment.succeeded", "data": {"order_id": order3["id"]}}
    assert (await send_webhook(api, event)).json()["outcome"] == "applied"  # no amount -> accepted


async def test_payment_failed_then_succeeded(api):
    a, order = await _order(api)
    failed = {"id": f"evt_{uuid.uuid4().hex}", "type": "payment.failed", "data": {"order_id": order["id"], "amount": order["total"]}}
    resp = await send_webhook(api, failed)
    assert resp.status_code == 200 and resp.json()["payment_status"] == "FAILED"
    assert (await set_status(api, order["id"], a["restaurants"][0], "ACCEPTED")).status_code == 409
    resp = await send_webhook(api, payment_event(order))
    assert resp.json()["payment_status"] == "PAID"
    assert (await set_status(api, order["id"], a["restaurants"][0], "ACCEPTED")).status_code == 200


async def test_payment_after_cancel_requires_refund(api):
    a, order = await _order(api)
    assert (await set_status(api, order["id"], a["customers"][0], "CANCELLED")).status_code == 200
    resp = await send_webhook(api, payment_event(order))
    assert resp.status_code == 200 and resp.json()["outcome"] == "refund_required"
    assert await _payment_status(api, a, order) == "REFUND_REQUIRED"


async def test_unknown_order_and_unknown_type(api):
    resp = await send_webhook(
        api, {"id": f"evt_{uuid.uuid4().hex}", "type": "payment.succeeded", "data": {"order_id": str(uuid.uuid4()), "amount": 1}}
    )
    assert resp.status_code == 200 and resp.json()["outcome"] == "order_not_found"
    resp = await send_webhook(
        api, {"id": f"evt_{uuid.uuid4().hex}", "type": "payment.succeeded", "data": {"order_id": "nope", "amount": 1}}
    )
    assert resp.status_code == 200 and resp.json()["outcome"] == "order_not_found"
    resp = await send_webhook(api, {"id": f"evt_{uuid.uuid4().hex}", "type": "charge.refunded", "data": {"order_id": str(uuid.uuid4())}})
    assert resp.status_code == 200 and resp.json()["outcome"] == "ignored"


async def test_invalid_payloads(api):
    raw = b"not json"
    resp = await api.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign(raw)})
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "INVALID_PAYLOAD"
    resp = await send_webhook(api, {"id": "evt_x", "type": "payment.succeeded", "data": {}})
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "INVALID_EVENT"
    resp = await send_webhook(api, {"type": "payment.succeeded", "data": {"order_id": str(uuid.uuid4())}})
    assert resp.status_code == 422


async def test_mock_checkout(api):
    a, order = await _order(api, customers=2)
    resp = await api.post("/api/payments/mock/checkout", json={"order_id": order["id"]}, headers=auth(a["restaurants"][0]))
    assert resp.status_code == 403
    resp = await api.post("/api/payments/mock/checkout", json={"order_id": order["id"]}, headers=auth(a["customers"][1]))
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "NOT_YOUR_ORDER"
    resp = await api.post("/api/payments/mock/checkout", json={"order_id": order["id"]}, headers=auth(a["customers"][0]))
    assert resp.status_code == 200, resp.text
    assert resp.json()["outcome"] == "applied" and resp.json()["payment_status"] == "PAID"
    assert (await set_status(api, order["id"], a["restaurants"][0], "ACCEPTED")).status_code == 200
