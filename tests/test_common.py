import pytest

from app.common import ApiError, InvalidSymbolError, normalize_symbol, unwrap_payload


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("btcusdt", "BTC-USDT"),
        ("BTC-USDT", "BTC-USDT"),
        ("eth/usdt", "ETH-USDT"),
        ("usdt_irt", "USDT-IRT"),
        ("USDTIRT", "USDT-IRT"),
        (" btc-usdt ", "BTC-USDT"),
    ],
)
def test_normalize_symbol_ok(raw, expected):
    assert normalize_symbol(raw) == expected


@pytest.mark.parametrize("raw", ["BTC", "", "IRT"])
def test_normalize_symbol_rejects_bad(raw):
    with pytest.raises(ValueError):
        normalize_symbol(raw)


def test_unwrap_wrapped_success():
    assert unwrap_payload({"code": 100, "msg": "OK", "data": {"a": 1}}) == {"a": 1}
    assert unwrap_payload({"code": 200, "msg": "OK", "data": [1, 2]}) == [1, 2]
    assert unwrap_payload({"code": 0, "msg": "OK", "data": None}) == {
        "code": 0,
        "msg": "OK",
        "data": None,
    }


def test_unwrap_bare_passthrough():
    assert unwrap_payload({"tickers": []}) == {"tickers": []}
    assert unwrap_payload([1, 2]) == [1, 2]


def test_unwrap_error_118():
    with pytest.raises(InvalidSymbolError):
        unwrap_payload({"code": 118, "error": "نماد نامعتبر است"})


def test_unwrap_other_error():
    with pytest.raises(ApiError):
        unwrap_payload({"code": 500, "msg": "خطای داخلی"})
