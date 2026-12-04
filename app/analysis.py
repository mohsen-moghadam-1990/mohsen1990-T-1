"""شاخص‌های سبک تحلیلی برای مرحلهٔ نمایش — بدون وابستگی خارجی.

هیچ‌کدام از این خروجی‌ها توصیهٔ معاملاتی نیستند؛ در مرحله‌های بعد، عامل‌های LLM
روی همین داده‌ها تحلیل عمیق‌تر خواهند داد.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from .models import Candle, OrderBook, Ticker


def _round(value: float | Decimal | None, nd: int = 6) -> float | None:
    return None if value is None else round(float(value), nd)


def sma(closes: Sequence[float], period: int) -> float | None:
    if period <= 0 or len(closes) < period:
        return None
    return sum(closes[-period:]) / period


def ema(closes: Sequence[float], period: int) -> float | None:
    if period <= 0 or len(closes) < period:
        return None
    alpha = 2.0 / (period + 1.0)
    value = sum(closes[:period]) / period
    for c in closes[period:]:
        value = alpha * c + (1 - alpha) * value
    return value


def rsi(closes: Sequence[float], period: int = 14) -> float | None:
    """RSI با هموارسازی وایلدر؛ خروجی بین ۰ و ۱۰۰."""
    if period <= 0 or len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [d if d > 0 else 0.0 for d in deltas]
    losses = [-d if d < 0 else 0.0 for d in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def book_stats(book: OrderBook, top: int = 10) -> dict[str, Any]:
    bb, ba = book.best_bid, book.best_ask
    spread = float(ba - bb) if (bb is not None and ba is not None) else None
    mid = float(book.mid) if book.mid is not None else None
    spread_pct = (spread / mid * 100.0) if (spread is not None and mid) else None
    bid_value = sum(float(p * q) for p, q in book.bids[:top])
    ask_value = sum(float(p * q) for p, q in book.asks[:top])
    total = bid_value + ask_value
    imbalance = (bid_value / total * 100.0) if total > 0 else None
    return {
        "bestBid": _round(bb),
        "bestAsk": _round(ba),
        "spread": _round(spread),
        "spreadPct": _round(spread_pct, 4),
        "mid": _round(mid),
        "bidAskImbalancePct": _round(imbalance, 2),
        "levelsUsed": min(top, len(book.bids)) + min(top, len(book.asks)),
    }


def realized_volatility_pct(closes: Sequence[float], period: int = 20) -> float | None:
    """انحراف معیار بازده‌های اخیر (٪) — سنجهٔ سادهٔ نوسان محقق‌شده."""
    if period <= 0 or len(closes) < period + 1:
        return None
    window = closes[-(period + 1) :]
    if any(c <= 0 for c in window):
        return None
    returns = [window[i] / window[i - 1] - 1.0 for i in range(1, len(window))]
    mean = sum(returns) / period
    variance = sum((r - mean) ** 2 for r in returns) / period
    return float((variance**0.5) * 100.0)


def atr(candles: Sequence[Candle], period: int = 14) -> float | None:
    """میانگین دامنهٔ واقعی (ATR) — سنجهٔ نوسان بر پایهٔ سقف/کف/بسته‌شدن قبلی."""
    if period <= 0 or len(candles) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(candles)):
        high = float(candles[i].high)
        low = float(candles[i].low)
        prev_close = float(candles[i - 1].close)
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    return sum(trs[-period:]) / period


def summarize(
    symbol: str, ticker: Ticker, book: OrderBook, candles: list[Candle], interval: str
) -> dict[str, Any]:
    """خلاصهٔ آماری یک نماد برای نمایش در داشبورد (نه توصیهٔ معاملاتی)."""
    closes = [float(c.close) for c in candles if c.close is not None]
    last = (
        float(ticker.last_price)
        if ticker.last_price is not None
        else (closes[-1] if closes else None)
    )
    change_pct = (
        float(ticker.price_change_percent) if ticker.price_change_percent is not None else None
    )
    stats = book_stats(book)
    s20 = _round(sma(closes, 20), 8)
    s50 = _round(sma(closes, 50), 8)
    r = _round(rsi(closes, 14), 2)

    notes: list[str] = []
    if r is not None:
        if r >= 70:
            notes.append("RSI بالای ۷۰ — منطقهٔ اشباع خرید")
        elif r <= 30:
            notes.append("RSI زیر ۳۰ — منطقهٔ اشباع فروش")
    if s20 is not None and s50 is not None:
        if s20 > s50:
            notes.append("SMA۲۰ بالای SMA۵۰ — تمایل صعودی کوتاه‌مدت")
        elif s20 < s50:
            notes.append("SMA۲۰ زیر SMA۵۰ — تمایل نزولی کوتاه‌مدت")
    if change_pct is not None:
        if change_pct >= 5:
            notes.append("رشد ۲۴ساعتهٔ قابل توجه")
        elif change_pct <= -5:
            notes.append("افت ۲۴ساعتهٔ قابل توجه")
    if stats["spreadPct"] is not None and stats["spreadPct"] > 0.5:
        notes.append("اسپرد نسبتاً بالا — عمق بازار کم است")
    if stats["bidAskImbalancePct"] is not None:
        if stats["bidAskImbalancePct"] >= 65:
            notes.append("فشار خرید در دفتر سفارش")
        elif stats["bidAskImbalancePct"] <= 35:
            notes.append("فشار فروش در دفتر سفارش")

    highs = [float(c.high) for c in candles if c.high is not None]
    lows = [float(c.low) for c in candles if c.low is not None]
    return {
        "symbol": symbol,
        "interval": interval,
        "generatedAtMs": int(time.time() * 1000),
        "lastPrice": _round(last, 8),
        "change24hPct": _round(change_pct, 2),
        "high24h": _round(ticker.high_price, 8),
        "low24h": _round(ticker.low_price, 8),
        "quoteVolume24h": _round(ticker.quote_volume, 2),
        "sma20": s20,
        "sma50": s50,
        "rsi14": r,
        "book": stats,
        "candles": {
            "count": len(candles),
            "firstOpenTimeMs": candles[0].open_time if candles else None,
            "lastOpenTimeMs": candles[-1].open_time if candles else None,
            "swingHigh": _round(max(highs), 8) if highs else None,
            "swingLow": _round(min(lows), 8) if lows else None,
        },
        "notes": notes[:5],
        "disclaimer": "این خروجی فقط خلاصهٔ آماری بازار است و توصیهٔ معاملاتی نیست.",
    }
