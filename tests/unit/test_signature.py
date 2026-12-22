import hashlib
import hmac
import time

import pytest

from app.payments.signature import (
    SignatureError,
    build_signature_header,
    compute_signature,
    parse_signature_header,
    verify_signature,
)

SECRET = "whsec_aiopen_r2_test"
BODY = b'{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"x","amount":447}}'


def _expected(t: int, body: bytes = BODY, secret: str = SECRET) -> str:
    return hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()


def test_compute_matches_spec_formula():
    assert compute_signature(SECRET, 1700000000, BODY) == _expected(1700000000)


def test_valid_signature_passes():
    now = int(time.time())
    verified = verify_signature(BODY, f"t={now},v1={_expected(now)}", SECRET, 300)
    assert verified.timestamp == now and verified.signature == _expected(now)


def test_build_header_round_trip():
    header = build_signature_header(SECRET, BODY)
    verify_signature(BODY, header, SECRET, 300)


def test_tampered_body_rejected():
    now = int(time.time())
    with pytest.raises(SignatureError) as exc:
        verify_signature(BODY + b" ", f"t={now},v1={_expected(now)}", SECRET, 300)
    assert exc.value.status_code == 401 and exc.value.code == "SIGNATURE_INVALID"


def test_wrong_secret_rejected():
    now = int(time.time())
    with pytest.raises(SignatureError) as exc:
        verify_signature(BODY, f"t={now},v1={_expected(now, secret='nope')}", SECRET, 300)
    assert exc.value.code == "SIGNATURE_INVALID"


def test_timestamp_swap_breaks_signature():
    now = int(time.time())
    with pytest.raises(SignatureError) as exc:
        verify_signature(BODY, f"t={now + 1},v1={_expected(now)}", SECRET, 300)
    assert exc.value.code == "SIGNATURE_INVALID"


def test_stale_timestamp_rejected_even_if_correctly_signed():
    old = int(time.time()) - 3600
    with pytest.raises(SignatureError) as exc:
        verify_signature(BODY, f"t={old},v1={_expected(old)}", SECRET, 300)
    assert exc.value.status_code == 401 and exc.value.code == "SIGNATURE_TIMESTAMP_OUT_OF_TOLERANCE"


def test_future_timestamp_rejected():
    future = int(time.time()) + 3600
    with pytest.raises(SignatureError) as exc:
        verify_signature(BODY, f"t={future},v1={_expected(future)}", SECRET, 300)
    assert exc.value.code == "SIGNATURE_TIMESTAMP_OUT_OF_TOLERANCE"


def test_within_tolerance_edge():
    now = 1_700_000_000
    t = now - 299
    assert verify_signature(BODY, f"t={t},v1={_expected(t)}", SECRET, 300, now=now).timestamp == t


def test_multiple_v1_any_match_passes():
    now = int(time.time())
    header = f"t={now}, v1={'0' * 64}, v1={_expected(now)}"
    assert verify_signature(BODY, header, SECRET, 300).signature == _expected(now)  # reports the v1 that matched


def test_uppercase_hex_and_spaces_tolerated():
    now = int(time.time())
    verified = verify_signature(BODY, f" t = {now} , v1 = {_expected(now).upper()} ", SECRET, 300)
    assert verified.timestamp == now and verified.signature == _expected(now)  # normalised to lower-case


def test_different_timestamp_gives_different_signature():
    """Why a provider re-delivery (fresh t) is distinguishable from a byte-identical replay."""
    now = int(time.time())
    first = verify_signature(BODY, f"t={now},v1={_expected(now)}", SECRET, 300)
    second = verify_signature(BODY, f"t={now - 5},v1={_expected(now - 5)}", SECRET, 300)
    assert first.signature != second.signature


@pytest.mark.parametrize("header", [None, "", "   "])
def test_missing_header(header):
    with pytest.raises(SignatureError) as exc:
        parse_signature_header(header)
    assert exc.value.status_code == 400 and exc.value.code == "SIGNATURE_MISSING"


@pytest.mark.parametrize("header", ["garbage", "t=abc,v1=ff", "v1=ff", "t=123", "t=123,v1=", "t=123;v1=ff"])
def test_malformed_header(header):
    with pytest.raises(SignatureError) as exc:
        parse_signature_header(header)
    assert exc.value.status_code == 400 and exc.value.code == "SIGNATURE_MALFORMED"


def test_unknown_schemes_ignored():
    t, sigs = parse_signature_header("t=5,v0=aaa,v1=bbb")
    assert t == 5 and sigs == ["bbb"]
