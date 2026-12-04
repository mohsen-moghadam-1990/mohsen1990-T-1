"""ساخت «عکس فوری بازار» (snapshot) — دادهٔ فشرده و قطعی برای پرامپت عامل‌ها.

خروجی این ماژول فقط از اندپوینت‌های عمومی صرافی می‌آید؛ هیچ اطلاعات حساسی
(کلید، توکن، مسیر خصوصی) در آن وجود ندارد و نبودش در آزمون‌ها چک می‌شود.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from ..analysis import atr, book_stats, realized_volatility_pct, rsi, sma
from ..common import normalize_symbol
from ..models import Candle, Ticker

DEFAULT_CANDLES_LIMIT = 300
DEFAULT_TRADES_LIMIT = 200
PROMPT_CANDLES_MAX = 120


class _MarketSource(Protocol):
    """حداقل رابط مورد نیاز از منبع دادهٔ بازار (OkexClient یا DemoProvider)."""

    def ticker(self, symbol: str) -> Ticker: ...
    def order_book(self, symbol: str, limit: int) -> Any: ...
    def candles(self, symbol: str, interval: str, limit: int) -> list[Candle]: ...
    def recent_trades(self, symbol: str, limit: int) -> list[Any]: ...


@dataclass(frozen=True)
class MarketSnapshot:
    """عکس فوری یکنواخت از وضعیت بازار یک نماد برای تحلیل."""

    symbol: str
    interval: str
    generated_at_ms: int
    ticker: dict[str, Any]
    indicators: dict[str, Any]
    candles: list[dict[str, Any]]
    book: dict[str, Any]
    trades: dict[str, Any]
    notes: list[str]

    def to_prompt_json(self, max_candles: int = PROMPT_CANDLES_MAX) -> str:
        """JSON فشرده برای پرامپت؛ تعداد کندل‌ها سقف‌دار تا هزینهٔ توکن کنترل شود."""
        rows = self.candles[-max_candles:] if max_candles > 0 else []
        compact = {
            "symbol": self.symbol,
            "interval": self.interval,
            "ticker": self.ticker,
            "indicators": self.indicators,
            "book": self.book,
            "trades": self.trades,
            "notes": self.notes,
            "candlesOldToNew": rows,
        }
        return json.dumps(compact, ensure_ascii=False, separators=(",", ":"))

    def to_dict(self, max_candles: int = 60) -> dict[str, Any]:
        rows = self.candles[-max_candles:] if max_candles > 0 else []
        return {
            "symbol": self.symbol,
            "interval": self.interval,
            "generatedAtMs": self.generated_at_ms,
            "ticker": self.ticker,
            "indicators": self.indicators,
            "book": self.book,
            "trades": self.trades,
            "notes": list(self.notes),
            "candles": rows,
        }


def _f(value: Decimal | None, nd: int = 8) -> float | None:
    return None if value is None else round(float(value), nd)


def build_snapshot(
    provider: _MarketSource,
    symbol: str,
    interval: str,
    candles_limit: int = DEFAULT_CANDLES_LIMIT,
    trades_limit: int = DEFAULT_TRADES_LIMIT,
) -> MarketSnapshot:
    """جمع‌آوری تیکر، دفتر سفارش، کندل‌ها و معاملات اخیر + سنجه‌های قطعی."""
    sym = normalize_symbol(symbol)
    ticker = provider.ticker(sym)
    book = provider.order_book(sym, 50)
    candles = provider.candles(sym, interval, candles_limit)
    trades = provider.recent_trades(sym, trades_limit)

    closes = [float(c.close) for c in candles if float(c.close) > 0]
    book_stats_d = book_stats(book, top=10)

    indicators: dict[str, Any] = {
        "sma20": _f(Decimal(str(sma(closes, 20) or 0))) if sma(closes, 20) is not None else None,
        "sma50": _f(Decimal(str(sma(closes, 50) or 0))) if sma(closes, 50) is not None else None,
        "rsi14": _f(Decimal(str(rsi(closes, 14) or 0)), 2) if rsi(closes, 14) is not None else None,
        "atr14": _f(Decimal(str(atr(candles, 14) or 0))) if atr(candles, 14) is not None else None,
        "realizedVolPct20": (
            _f(Decimal(str(realized_volatility_pct(closes, 20) or 0)), 3)
            if realized_volatility_pct(closes, 20) is not None
            else None
        ),
        "candleCount": len(candles),
        "firstCandleTimeMs": candles[0].open_time if candles else None,
        "lastCandleTimeMs": candles[-1].open_time if candles else None,
    }

    # فشار تهاجمی خرید از معاملات اخیر: isBuyerMaker=False یعنی خریدار taker بوده است
    directional = [t for t in trades if t.is_buyer_maker is not None]
    buy_count = sum(1 for t in directional if t.is_buyer_maker is False)
    trades_summary: dict[str, Any] = {
        "sampleCount": len(directional),
        "buyPressurePct": round(buy_count / len(directional) * 100.0, 2) if directional else None,
        "quoteVolumeSum": _f(
            sum(
                ((t.quote_qty if t.quote_qty is not None else Decimal(0)) for t in trades),
                Decimal(0),
            ),
            2,
        ),
        "lastTradePrice": _f(trades[0].price) if trades else None,
    }

    levels = {
        "bidsTop": [{"p": _f(p), "q": _f(q)} for p, q in book.bids[:10]],
        "asksTop": [{"p": _f(p), "q": _f(q)} for p, q in book.asks[:10]],
    }
    book_d = {**book_stats_d, **levels}

    from ..analysis import summarize as summarize_market

    summary = summarize_market(sym, ticker, book, candles, interval)

    return MarketSnapshot(
        symbol=sym,
        interval=interval,
        generated_at_ms=int(time.time() * 1000),
        ticker=ticker.to_dict(),
        indicators=indicators,
        candles=[c.to_dict() for c in candles],
        book=book_d,
        trades=trades_summary,
        notes=list(summary.get("notes", [])),
    )
