from decimal import Decimal

from app.analysis import book_stats, ema, rsi, sma, summarize
from app.models import Candle, OrderBook, Ticker


def test_sma_exact():
    assert sma([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 5) == 8.0
    assert sma([1, 2], 5) is None


def test_ema_flat_series():
    e = ema([10.0] * 50, 10)
    assert e is not None and abs(e - 10.0) < 1e-9


def test_rsi_extremes_and_flat():
    up = [100.0 + i for i in range(30)]
    assert rsi(up, 14) == 100.0
    down = [100.0 - i for i in range(30)]
    assert rsi(down, 14) == 0.0
    flat = [50.0] * 30
    assert rsi(flat, 14) == 50.0


def test_rsi_short_series_none():
    assert rsi([1, 2, 3], 14) is None


def _book() -> OrderBook:
    return OrderBook(
        symbol="BTC-USDT",
        bids=((Decimal("99"), Decimal("1")), (Decimal("98"), Decimal("1"))),
        asks=((Decimal("101"), Decimal("1")), (Decimal("102"), Decimal("3"))),
    )


def test_book_stats():
    s = book_stats(_book())
    assert s["bestBid"] == 99.0
    assert s["bestAsk"] == 101.0
    assert s["spread"] == 2.0
    assert s["mid"] == 100.0
    assert s["spreadPct"] == 2.0
    # notional خرید=197 و فروش=405 → حدود ۳۲٫۷٪
    assert 32 < s["bidAskImbalancePct"] < 34


def _ticker() -> Ticker:
    return Ticker(
        symbol="BTC-USDT",
        last_price=Decimal("200.5"),
        open_price=Decimal("195.0"),
        high_price=Decimal("202.0"),
        low_price=Decimal("194.0"),
        volume=Decimal("10"),
        quote_volume=Decimal("2000"),
        price_change=Decimal("5.5"),
        price_change_percent=Decimal("2.8"),
        weighted_avg_price=Decimal("198.0"),
        update_time=1,
    )


def _candles(n: int = 30) -> list[Candle]:
    return [
        Candle(
            open_time=1_733_374_800_000 - (n - 1 - i) * 3_600_000,
            open=Decimal(100 + i),
            high=Decimal(101 + i),
            low=Decimal(99 + i),
            close=Decimal(100 + i),
            volume=Decimal("1"),
        )
        for i in range(n)
    ]


def test_summarize_shape_and_values():
    out = summarize("BTC-USDT", _ticker(), _book(), _candles(30), "1h")
    assert out["symbol"] == "BTC-USDT"
    assert out["interval"] == "1h"
    assert out["sma20"] == sum(range(110, 130)) / 20  # میانگین ۲۰ کندهٔ آخر
    assert 0 <= out["rsi14"] <= 100
    assert out["book"]["spread"] == 2.0
    assert out["candles"]["count"] == 30
    assert isinstance(out["notes"], list)
    assert "این خروجی" in out["disclaimer"]
