"""منبع دادهٔ نمایشی (ساختگی) برای پیش‌نمایش رابط کاربری.

⚠️ این داده‌ها هیچ ربطی به صرافی ندارند و فقط وقتی OKEX_DEMO=1 استفاده می‌شوند
تا بتوان UI را جایی که دسترسی به sapi.ok-ex.io نیست (مثل پیش‌نمایش سندباکس) دید.
داده‌ها تصادفیِ «قطعی» (seed شده) هستند تا بین اجراها پایدار بمانند.
"""

from __future__ import annotations

import math
import random
import time
import zlib
from decimal import Decimal

from . import models as m
from .client import BASE_URL, INTERVAL_MS
from .common import InvalidSymbolError, normalize_symbol

_SEED_ASSETS = [
    ("BTC", 96450.0),
    ("ETH", 3542.0),
    ("SOL", 187.4),
    ("XRP", 2.28),
    ("DOGE", 0.312),
    ("ADA", 0.87),
    ("AVAX", 36.7),
    ("TON", 5.14),
    ("TRX", 0.241),
    ("LINK", 22.9),
    ("SHIB", 0.0000218),
    ("NOT", 0.0087),
]

_SIGMA = {"1m": 0.0015, "5m": 0.003, "15m": 0.005, "1h": 0.010, "4h": 0.020, "1d": 0.035}


class DemoProvider:
    """همان رابط OkexClient، با دادهٔ ساختگی — فقط برای توسعه/پیش‌نمایش."""

    demo = True
    read_only = True
    base_url = BASE_URL

    def __init__(self, now_ms: int | None = None) -> None:
        self._now = int(now_ms if now_ms is not None else time.time() * 1000)

    @staticmethod
    def _rng(*parts: object) -> random.Random:
        return random.Random(zlib.crc32("|".join(map(str, parts)).encode("utf-8")))

    def _pairs_spec(self) -> list[tuple[str, str]]:
        return [(base, "USDT") for base, _ in _SEED_ASSETS] + [("USDT", "IRT")]

    def _last(self, base: str, quote: str) -> float:
        r = self._rng(base, quote, "last")
        price0 = 685_000.0 if quote == "IRT" else dict(_SEED_ASSETS)[base]
        return price0 * (1 + r.uniform(-0.08, 0.08))

    @staticmethod
    def _tick(price: float) -> float:
        if price >= 1000:
            return 0.1
        if price >= 1:
            return 0.001
        if price >= 0.01:
            return 0.0001
        return 1e-8

    # ---------------- رابط عمومی ----------------
    @staticmethod
    def _d(value: float | int | str) -> Decimal:
        """Decimal قطعی برای مقادیر ساختگی (برخلاف models.dec هرگز None برنمی‌گرداند)."""
        return Decimal(str(value))

    def pairs(self) -> list[m.Pair]:
        out = []
        for base, quote in self._pairs_spec():
            price = self._last(base, quote)
            out.append(
                m.Pair(
                    symbol=f"{base}-{quote}",
                    base=base,
                    quote=quote,
                    price_tick=m.dec(self._tick(price) if quote == "USDT" else "1"),
                    quantity_tick=m.dec("0.0001" if quote == "USDT" else "0.5"),
                    min_notional=m.dec("5" if quote == "USDT" else "500000"),
                    max_notional=m.dec("200000" if quote == "USDT" else "50000000000"),
                    order_types=("LIMIT", "MARKET", "STOP_LIMIT", "STOP_MARKET"),
                    is_trade=True,
                    is_cancel_order=True,
                )
            )
        return out

    def tickers(self) -> list[m.Ticker]:
        out = []
        for base, quote in self._pairs_spec():
            sym = f"{base}-{quote}"
            last = self._last(base, quote)
            r = self._rng(sym, "t24", self._now // 3_600_000)
            change = r.uniform(-0.15, 0.15)
            open_p = last / (1 + change)
            high = max(last, open_p) * (1 + r.uniform(0, 0.03))
            low = min(last, open_p) * (1 - r.uniform(0, 0.03))
            qv = math.exp(r.gauss(math.log(150_000), 1.0))
            if quote == "IRT":
                qv *= self._last("USDT", "IRT")
            out.append(
                m.Ticker(
                    symbol=sym,
                    last_price=m.dec(last),
                    open_price=m.dec(open_p),
                    high_price=m.dec(high),
                    low_price=m.dec(low),
                    volume=m.dec(qv / last),
                    quote_volume=m.dec(qv),
                    price_change=m.dec(last - open_p),
                    price_change_percent=m.dec(change * 100),
                    weighted_avg_price=m.dec((high + low + last) / 3),
                    update_time=self._now,
                )
            )
        return out

    def ticker(self, symbol: str) -> m.Ticker:
        sym = normalize_symbol(symbol)
        for t in self.tickers():
            if t.symbol == sym:
                return t
        raise InvalidSymbolError(f"نماد {sym} در دادهٔ نمایشی وجود ندارد")

    def order_book(self, symbol: str, limit: int = 20) -> m.OrderBook:
        sym = normalize_symbol(symbol)
        last = self._last(*sym.split("-"))
        tick = self._tick(last) or last * 1e-4
        r = self._rng(sym, "book", self._now // 60_000)
        size = max(1, min(int(limit), 100))
        bids: list[tuple[Decimal, Decimal]] = []
        asks: list[tuple[Decimal, Decimal]] = []
        for i in range(size):
            level_qv = math.exp(r.gauss(math.log(4_000), 0.9))
            qty = max(level_qv / (last + tick * (i + 1)), 1e-12)
            asks.append((self._d(last + tick * (i + 1)), self._d(qty)))
            bids.append((self._d(last - tick * (i + 1)), self._d(qty * (1 + r.uniform(-0.3, 0.3)))))
        return m.OrderBook(
            symbol=sym, bids=tuple(bids), asks=tuple(asks), update_id=self._now // 1000
        )

    def recent_trades(self, symbol: str, limit: int = 30) -> list[m.Trade]:
        sym = normalize_symbol(symbol)
        last = self._last(*sym.split("-"))
        r = self._rng(sym, "trades", self._now // 30_000)
        out = []
        for i in range(max(1, min(int(limit), 200))):
            price = last * (1 + r.gauss(0, 0.0004))
            qty = max(math.exp(r.gauss(math.log(0.05), 1.1)), 1e-9)
            out.append(
                m.Trade(
                    id=str(self._now // 1000 - i),
                    price=m.dec(price),
                    qty=m.dec(qty),
                    quote_qty=m.dec(price * qty),
                    time=self._now - i * 2_000,
                    is_buyer_maker=bool(r.getrandbits(1)),
                )
            )
        return out

    def candles(self, symbol: str, interval: str = "1h", limit: int = 200) -> list[m.Candle]:
        if interval not in _SIGMA:
            raise ValueError(f"بازهٔ نامعتبر «{interval}»؛ بازه‌های مجاز: {', '.join(_SIGMA)}")
        sym = normalize_symbol(symbol)
        base, quote = sym.split("-")
        step = INTERVAL_MS[interval]
        end = self._now // step * step
        n = max(2, min(int(limit), 500))
        r = self._rng(sym, interval, "candles")
        target = self._last(base, quote)
        log_rets = [r.gauss(0.00005, _SIGMA[interval]) for _ in range(n)]
        closes = [1.0]
        for lr in log_rets:
            closes.append(closes[-1] * math.exp(lr))
        scale = target / closes[-1]
        closes = [c * scale for c in closes[1:]]
        qv_level = math.exp(r.gauss(math.log(120_000), 1.0))
        out = []
        for i, c in enumerate(closes):
            t = end - (n - 1 - i) * step
            o = closes[i - 1] if i else c / math.exp(log_rets[0])
            hi = max(o, c) * (1 + abs(r.gauss(0, 0.002)))
            lo = min(o, c) * (1 - abs(r.gauss(0, 0.002)))
            qv = qv_level * (0.4 + r.random() * 1.6)
            out.append(
                m.Candle(
                    open_time=t,
                    open=self._d(o),
                    high=self._d(hi),
                    low=self._d(lo),
                    close=self._d(c),
                    volume=self._d(qv / c),
                )
            )
        return out
