from decimal import Decimal

import httpx
import pytest

from app.client import OkexClient
from app.common import InvalidSymbolError, NetworkError, ReadOnlyViolationError
from tests.fake import H, make_client


def test_all_requests_are_get():
    client, transport = make_client()
    with client:
        client.pairs()
        client.tickers()
        client.ticker("BTC-USDT")
        client.order_book("BTC-USDT")
        client.recent_trades("BTC-USDT")
        client.candles("BTC-USDT", "1h", 10)
    assert transport.requests
    assert all(r.method == "GET" for r in transport.requests)


def test_no_auth_headers_sent():
    client, transport = make_client()
    with client:
        client.ticker("BTC-USDT")
    keys = {k.lower() for k in transport.requests[-1].headers.keys()}
    assert not ({"x-api-key", "x-signature", "x-timestamp"} & keys)


def test_private_path_is_refused():
    client, _ = make_client()
    with client:
        with pytest.raises(ReadOnlyViolationError):
            client._get("/api/v1/spot/private/balances")


def test_tickers_parse():
    client, _ = make_client()
    with client:
        ts = client.tickers()
    assert [t.symbol for t in ts] == ["BTC-USDT", "ETH-USDT"]
    assert ts[0].last_price == Decimal("96450.5")
    assert ts[0].update_time == 1733374800000
    assert ts[1].quote_volume == Decimal("29761000.0")


def test_ticker_invalid_symbol():
    client, _ = make_client()
    with client:
        with pytest.raises(InvalidSymbolError):
            client.ticker("BAD-USDT")


def test_symbol_normalization_in_client():
    client, transport = make_client()
    with client:
        t = client.ticker("btcusdt")
    assert t.symbol == "BTC-USDT"
    assert transport.requests[-1].url.path.endswith("/ticker/BTC-USDT")


def test_order_book_snap_and_parse():
    client, transport = make_client()
    with client:
        book = client.order_book("BTC-USDT", limit=3)
    assert transport.requests[-1].url.params["limit"] == "5"
    assert book.best_bid == Decimal("96450.0")
    assert book.best_ask == Decimal("96451.0")
    assert book.spread == Decimal("1.0")
    assert book.bids[1] == (Decimal("96449.5"), Decimal("1.25"))


def test_order_book_limit_cap():
    client, transport = make_client()
    with client:
        client.order_book("BTC-USDT", limit=1000)
    assert transport.requests[-1].url.params["limit"] == "100"


def test_trades_cap():
    client, transport = make_client()
    with client:
        trades = client.recent_trades("BTC-USDT", limit=5000)
    assert transport.requests[-1].url.params["limit"] == "1000"
    assert trades[0].id == "t3"
    assert trades[0].is_buyer_maker is True


def test_candles_sorted_offgrid_dropped():
    client, _ = make_client()
    with client:
        cs = client.candles("BTC-USDT", "1h", 50)
    times = [c.open_time for c in cs]
    assert times == sorted(times)  # قدیم → جدید
    assert all(t % H == 0 for t in times)  # میلهٔ خارج از شبکه حذف شده
    assert len(cs) == 6
    assert cs[-1].close == Decimal("200.5")  # جدیدترین


def test_candles_wrapped_payload():
    routes = {}
    from tests.fake import default_routes

    routes = default_routes()
    routes["/api/v1/spot/public/candles"] = {"code": 100, "msg": "OK", "data": {"res": routes["/api/v1/spot/public/candles"]["res"]}}
    client, _ = make_client(routes=routes)
    with client:
        cs = client.candles("BTC-USDT", "1h", 10)
    assert len(cs) == 6


def test_candles_invalid_interval():
    client, _ = make_client()
    with client:
        with pytest.raises(ValueError):
            client.candles("BTC-USDT", "2h", 10)


def test_transport_error_becomes_network_error():
    class TimeoutTransport(httpx.BaseTransport):
        def handle_request(self, request):
            raise httpx.ConnectTimeout("timed out")

    client = OkexClient(transport=TimeoutTransport(), min_request_interval=0, max_retries=0)
    with client:
        with pytest.raises(NetworkError):
            client.tickers()
