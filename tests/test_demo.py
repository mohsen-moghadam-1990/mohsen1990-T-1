import pytest

from app.common import InvalidSymbolError
from app.demo import DemoProvider

NOW = 1_733_374_800_000  # هم‌تراز با شبکهٔ ۱ ساعته


def test_demo_tickers_and_ticker():
    p = DemoProvider(now_ms=NOW)
    ts = p.tickers()
    assert len(ts) >= 10
    t = p.ticker("BTC-USDT")
    assert t.last_price is not None and float(t.last_price) > 0
    assert p.ticker("usdtirt").symbol == "USDT-IRT"
    with pytest.raises(InvalidSymbolError):
        p.ticker("ZZZ-USDT")


def test_demo_candles_ascending():
    p = DemoProvider(now_ms=NOW)
    cs = p.candles("BTC-USDT", "1h", 50)
    assert len(cs) == 50
    times = [c.open_time for c in cs]
    assert times == sorted(times)
    assert all(t % 3_600_000 == 0 for t in times)


def test_demo_book_and_trades():
    p = DemoProvider(now_ms=NOW)
    b = p.order_book("BTC-USDT", 20)
    assert b.best_ask is not None and b.best_bid is not None
    assert b.best_ask > b.best_bid
    trades = p.recent_trades("BTC-USDT", 10)
    assert len(trades) == 10
    assert all(t.price is not None for t in trades)


def test_demo_pairs():
    p = DemoProvider(now_ms=NOW)
    syms = [x.symbol for x in p.pairs()]
    assert "BTC-USDT" in syms and "USDT-IRT" in syms
