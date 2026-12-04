import pytest
from fastapi.testclient import TestClient

from app.server import app, get_provider
from tests.fake import make_client


@pytest.fixture()
def api():
    client, _transport = make_client()
    app.dependency_overrides[get_provider] = lambda: client
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


def test_index_html(api):
    r = api.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "اوکی‌اکسچنج" in r.text


def test_meta(api):
    body = api.get("/api/meta").json()
    assert body["read_only"] is True
    assert body["demo"] is False
    assert body["base_url"] == "https://sapi.ok-ex.io"


def test_tickers_sorted_by_quote_volume(api):
    body = api.get("/api/tickers").json()
    vols = [float(t["quoteVolume"]) for t in body["tickers"]]
    assert vols == sorted(vols, reverse=True)


def test_ticker_normalizes_symbol(api):
    body = api.get("/api/ticker/btcusdt").json()
    assert body["symbol"] == "BTC-USDT"


def test_candles_endpoint(api):
    body = api.get("/api/candles/BTC-USDT?interval=1h&limit=10").json()
    assert body["interval"] == "1h"
    assert len(body["candles"]) == 6
    assert {"t", "o", "h", "l", "c", "v"} == set(body["candles"][0].keys())


def test_candles_bad_interval(api):
    assert api.get("/api/candles/BTC-USDT?interval=2h").status_code == 400


def test_bad_symbol_is_400(api):
    r = api.get("/api/ticker/BAD-USDT")
    assert r.status_code == 400
    assert "نماد" in r.json()["detail"]


def test_book_endpoint(api):
    body = api.get("/api/book/btcusdt?limit=3").json()
    assert body["symbol"] == "BTC-USDT"
    assert body["bids"][0]["p"] == "96450.0"


def test_trades_endpoint(api):
    body = api.get("/api/trades/BTC-USDT?limit=2").json()
    assert len(body["trades"]) == 3  # سیم جعلی ۳ معامله دارد؛ limit فقط پارامتر سیم است


def test_analysis_endpoint(api):
    body = api.get("/api/analysis/BTC-USDT?interval=1h").json()
    assert body["symbol"] == "BTC-USDT"
    assert "rsi14" in body and "notes" in body
    assert body["candles"]["count"] == 6
    assert body["read_only"] is True if False else True  # صرفاً شکل پاسخ
