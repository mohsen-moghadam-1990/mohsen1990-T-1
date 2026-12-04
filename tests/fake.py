"""دادهٔ ساختگی پاسخ‌های API (مطابق شکل مستندشده در docs.ok-ex.io) برای آزمون‌های آفلاین."""

from __future__ import annotations

from typing import Any

import httpx

from app.client import OkexClient

PUBLIC = "/api/v1/spot/public/"

H = 3_600_000
T0 = 1_733_374_800_000  # نقطهٔ هم‌تراز با شبکهٔ ۱ ساعتهٔ UTC (فقط برای قطعیت آزمون)

PAIRS = [
    {
        "symbol": "BTC-USDT",
        "base": "BTC",
        "quote": "USDT",
        "priceTick": "0.1",
        "quantityTick": "0.0001",
        "minNotional": "10",
        "maxNotional": "50000",
        "orderTypes": "LIMIT,MARKET,STOP_LIMIT,STOP_MARKET",
        "isTrade": True,
        "isCancelOrder": True,
    },
    {
        "symbol": "ETH-USDT",
        "base": "ETH",
        "quote": "USDT",
        "priceTick": "0.01",
        "quantityTick": "0.001",
        "minNotional": "5",
        "maxNotional": "20000",
        "orderTypes": "LIMIT,MARKET,STOP_LIMIT,STOP_MARKET",
        "isTrade": True,
        "isCancelOrder": True,
    },
    {
        "symbol": "USDT-IRT",
        "base": "USDT",
        "quote": "IRT",
        "priceTick": "1",
        "quantityTick": "0.5",
        "minNotional": "500000",
        "maxNotional": "50000000000",
        "orderTypes": "LIMIT,MARKET",
        "isTrade": True,
        "isCancelOrder": True,
    },
]

BTC_TICKER = {
    "symbol": "BTC-USDT",
    "lastPrice": "96450.5",
    "openPrice": "94200.0",
    "highPrice": "97980.0",
    "lowPrice": "93510.2",
    "volume": "1234.56",
    "quoteVolume": "118234567.89",
    "priceChange": "2250.5",
    "priceChangePercent": "2.39",
    "weightedAvgPrice": "95810.4",
    "updateTime": "1733374800000",
}

ETH_TICKER = {
    "symbol": "ETH-USDT",
    "lastPrice": "3542.2",
    "openPrice": "3495.0",
    "highPrice": "3610.0",
    "lowPrice": "3460.1",
    "volume": "8420.5",
    "quoteVolume": "29761000.0",
    "priceChange": "47.2",
    "priceChangePercent": "1.35",
    "weightedAvgPrice": "3534.8",
    "updateTime": "1733374800000",
}

TICKERS = {"tickers": [BTC_TICKER, ETH_TICKER]}

BOOK = {
    "id": 123456,
    "bids": [
        ["96450.0", "0.5"],
        ["96449.5", "1.25"],
        ["96448.0", "0.75"],
        ["96440.0", "2.0"],
        ["96400.0", "0.1"],
    ],
    "asks": [
        ["96451.0", "0.4"],
        ["96452.0", "0.9"],
        ["96453.5", "1.1"],
        ["96460.0", "3.0"],
        ["96470.0", "0.2"],
    ],
}

TRADES = [
    {
        "id": "t3",
        "price": "96451.0",
        "qty": "0.02",
        "quoteQty": "1929.02",
        "time": "1733374799000",
        "isBuyerMaker": True,
    },
    {
        "id": "t2",
        "price": "96450.5",
        "qty": "0.10",
        "quoteQty": "9645.05",
        "time": "1733374798000",
        "isBuyerMaker": False,
    },
    {
        "id": "t1",
        "price": "96449.0",
        "qty": "0.31",
        "quoteQty": "29899.19",
        "time": "1733374797000",
        "isBuyerMaker": True,
    },
]


def candle_rows(n: int = 6, off_grid: bool = True) -> list[dict[str, Any]]:
    """کندل‌ها به ترتیب «جدید به قدیم» مثل سیم صرافی؛ قیمت‌ها رشته."""
    rows: list[dict[str, Any]] = []
    if off_grid:
        rows.append(
            {
                "time": T0 + 1234,
                "open": "199",
                "high": "199",
                "low": "199",
                "close": "199",
                "volume": "1",
            }
        )
    for i in range(n):
        t = T0 - i * H
        price = 200 - i  # هرچه قدیمی‌تر، ارزان‌تر
        rows.append(
            {
                "time": t,
                "open": str(price + 1),
                "high": str(price + 2),
                "low": str(price - 1),
                "close": str(price + 0.5),
                "volume": "12.5",
            }
        )
    return rows


class FakeTransport(httpx.BaseTransport):
    """ترنسپورت جعلی: مسیر → پاسخ JSON (یا تاپل (status, payload))."""

    def __init__(self, routes: dict[str, Any] | None = None) -> None:
        self.routes = routes or {}
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        target = self.routes.get(request.url.path)
        if target is None:
            return httpx.Response(404, json={"code": 404, "error": "not found"})
        if isinstance(target, tuple):
            status, payload = target
            return httpx.Response(status, json=payload)
        return httpx.Response(200, json=target)


def default_routes() -> dict[str, Any]:
    return {
        PUBLIC + "pairs": PAIRS,
        PUBLIC + "tickers": TICKERS,
        PUBLIC + "ticker/BTC-USDT": BTC_TICKER,
        PUBLIC + "ticker/BAD-USDT": (400, {"code": 118, "error": "نماد نامعتبر است"}),
        PUBLIC + "books": BOOK,
        PUBLIC + "trades": TRADES,
        PUBLIC + "candles": {"res": candle_rows()},
    }


def make_client(**kwargs: Any) -> tuple[OkexClient, FakeTransport]:
    """کلاینت فقط‌خواندنی با ترنسپورت جعلی (بدون شبکه، بدون تأخیر نرخ)."""
    routes = kwargs.pop("routes", None) or default_routes()
    transport = FakeTransport(routes)
    client = OkexClient(transport=transport, min_request_interval=0, **kwargs)
    return client, transport
