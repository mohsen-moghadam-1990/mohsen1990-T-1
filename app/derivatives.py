"""تحلیل ریسک بازار تعهدی — فقط‌خواندنی، بر اساس دادهٔ واقعی و حقایق تأییدشده.

واقعیت تأییدشده (بدون حدس):
- بازار تعهدی روی پلتفرم وب اوکی‌اکسچنج وجود دارد: اهرم تا ۱۵۰x، مارجین Cross،
  خرید/فروش موقعیت، انواع سفارش limit/market/stop و حد سود/حد زیان
  (بررسی‌های مستقل: cryptobaz، zoomarz، feedbeen — ادعای خود صرافی).
- اما مستندات رسمی REST API (docs.ok-ex.io) هیچ اندپوینت تعهدی‌ای مستند نکرده؛
  صفحهٔ market-api صراحتاً «بازار اسپات (حرفه‌ای)» است و کانکتور متن‌باز بررسی‌شده
  هم فقط اسپات دارد. طبق بررسی ما، ثبت سفارش تعهدی از طریق API غیرفعال است.
- بنابراین این ماژول هیچ کلاینت تعهدی‌ای نمی‌سازد و هیچ اندپوینت ساختگی‌ای ندارد؛
  تحلیل ریسک تعهدی را از دادهٔ واقعیِ در دسترس (قیمت و کندل اسپات همان دارایی)
  با فرمول‌های استاندارد و شفاف محاسبه می‌کند.

فرمول‌ها (ریاضی استاندارد، مستقل از صرافی):
- قیمت لیکویید نظری (بدون MMR و کارمزد): لانگ → ورود×(1−1/اهرم)، شورت → ورود×(1+1/اهرم)
  رابطهٔ «فاصلهٔ لیکویید ≈ ۱/اهرم» تعریف ریاضی اهرم است.
- فاصلهٔ لیکویید واقعی کمی کمتر از حد نظری است (نرخ مارجین نگهداری + کارمزد)؛
  این دو پارامتر در مستندات عمومی صرافی منتشر نشده‌اند و همین‌جا صریح هشدار داده می‌شود.
- ATR14 و نسبت «فاصلهٔ لیکویید به نوسان معمول» سنجهٔ ریسک تحلیلی است (توصیه نیست).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol

from .analysis import atr
from .common import normalize_symbol
from .models import Candle, Ticker

# اهرم‌های تحلیلی پیش‌فرض — سقف ۱۵۰ بر اساس ادعای خود صرافی در وب‌سایت است؛
# برای هر نماد ممکن است سقف واقعی کمتر باشد (در مستندات API منتشر نشده).
DEFAULT_LEVERAGES = (2, 3, 5, 10, 25, 50, 75, 100, 125, 150)
MAX_LEVERAGE = 150

# طبقهٔ ریسک بر اساس نسبت «فاصلهٔ لیکویید به ATR» — آستانه‌های تحلیلی این پروژه
RISK_THRESHOLDS = (("بحرانی", 1.5), ("بسیار بالا", 3.0), ("بالا", 6.0), ("متوسط", 12.0))

PLATFORM_FACTS: dict[str, Any] = {
    "marketExists": True,
    "maxLeverageClaimed": 150,
    "marginModeClaimed": "Cross",
    "orderTypesOnWeb": ["LIMIT", "MARKET", "STOP_LIMIT", "STOP_MARKET"],
    "apiEndpointsDocumented": False,
    "apiOrderPlacement": "disabled",
    "sources": [
        "https://docs.ok-ex.io/docs/api/market-api (فقط اسپات)",
        "https://cryptobaz.io/exchanges/ok-exchange",
        "https://zoomarz.com/exchanges/ok-ex/",
        "کانکتور متن‌باز بررسی‌شده (فقط اسپات)",
    ],
    "note": (
        "بازار تعهدی روی وب‌سایت فعال است اما هیچ اندپوینت تعهدی در مستندات رسمی REST منتشر "
        "نشده؛ طبق بررسی ما ثبت سفارش تعهدی با API غیرفعال است. این ماژول فقط تحلیل ریسک "
        "می‌کند و هرگز سفارش تعهدی نمی‌سازد."
    ),
}


class _MarketSource(Protocol):
    """حداقل رابط منبع داده — فقط اندپوینت‌های عمومی اسپات."""

    def ticker(self, symbol: str) -> Ticker: ...
    def candles(self, symbol: str, interval: str, limit: int) -> list[Candle]: ...


def theoretical_liquidation(entry: Decimal, side: str, leverage: int) -> Decimal:
    """قیمت لیکویید نظری (بدون MMR/کارمزد) — لانگ زیر ورود، شورت بالای ورود."""
    if leverage <= 0:
        raise ValueError("اهرم باید مثبت باشد")
    if side == "long":
        return entry * (Decimal(1) - Decimal(1) / Decimal(leverage))
    if side == "short":
        return entry * (Decimal(1) + Decimal(1) / Decimal(leverage))
    raise ValueError("جهت باید long یا short باشد")


def _round(value: Decimal, places: str) -> Decimal:
    return value.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def analyze_leverage_risk(
    provider: _MarketSource,
    symbol: str,
    side: str,
    leverage: int,
    entry_price: Decimal | str | None = None,
    interval: str = "1h",
) -> dict[str, Any]:
    """تحلیل ریسک یک موقعیت تعهدی فرضی روی دادهٔ واقعی بازار (فقط‌خواندنی)."""
    if side not in ("long", "short"):
        raise ValueError("جهت باید long یا short باشد")
    leverage = int(leverage)
    if not 1 <= leverage <= MAX_LEVERAGE:
        raise ValueError(f"اهرم باید بین ۱ تا {MAX_LEVERAGE} باشد")
    sym = normalize_symbol(symbol)
    ticker = provider.ticker(sym)
    if ticker.last_price is None:
        raise ValueError(f"قامتی برای {sym} در دسترس نیست")
    entry = Decimal(str(entry_price)) if entry_price is not None else ticker.last_price
    if entry <= 0:
        raise ValueError("قیمت ورود باید مثبت باشد")

    candles = provider.candles(sym, interval, 100)
    atr14 = atr(candles, 14)
    liq = theoretical_liquidation(entry, side, leverage)
    distance = abs(entry - liq)
    distance_pct = distance / entry * Decimal(100)
    atr_pct: Decimal | None = None
    if atr14 is not None and entry > 0:
        atr_pct = Decimal(str(atr14)) / entry * Decimal(100)

    ratio: float | None = None
    risk_class = "نامشخص"
    if atr_pct is not None and atr_pct > 0:
        ratio = float(distance_pct / atr_pct)
        for label, threshold in RISK_THRESHOLDS:
            if ratio < threshold:
                risk_class = label
                break
        else:
            risk_class = "کم"

    notes: list[str] = []
    notes.append(
        f"در اهرم {leverage}x، حرکت قیمتی حدود {float(distance_pct):.2f}٪ علیه شما به لیکویید نظری می‌رسد."
    )
    if atr_pct is not None:
        notes.append(f"نوسان معمول هر کندل {interval} حدود {float(atr_pct):.2f}٪ است (ATR14).")
        if ratio is not None and ratio < 3:
            notes.append(
                "فاصلهٔ لیکویید کمتر از ۳ برابر نوسان معمول است — ریسک لیکوییدشدن با یک جهش شدید واقعی است."
            )
    notes.append(
        "لیکویید واقعی زودتر از حد نظری رخ می‌دهد (مارجین نگهداری + کارمزد؛ در مستندات صرافی منتشر نشده)."
    )
    if PLATFORM_FACTS["maxLeverageClaimed"] and leverage > 50:
        notes.append(
            "اهرم‌های بالای ۵۰x طبق بررسی‌های مستقل، ریسک لیکوییدشدن سریع دارند؛ ادعای ۱۵۰x صرافی است و سقف هر نماد ممکن است کمتر باشد."
        )

    return {
        "symbol": sym,
        "side": side,
        "leverage": leverage,
        "interval": interval,
        "entryPrice": format(_round(entry, "0.00000001"), "f"),
        "lastPrice": format(_round(ticker.last_price, "0.00000001"), "f"),
        "liquidationPriceTheoretical": format(_round(liq, "0.00000001"), "f"),
        "liquidationDistancePct": float(_round(distance_pct, "0.01")),
        "atr14": atr14,
        "atrPct": float(_round(atr_pct, "0.0001")) if atr_pct is not None else None,
        "liqDistanceToAtr": round(ratio, 2) if ratio is not None else None,
        "riskClass": risk_class,
        "leverageOptions": list(DEFAULT_LEVERAGES),
        "read_only": True,
        "facts": PLATFORM_FACTS,
        "disclaimer": (
            "تحلیل ریسک، توصیهٔ معاملاتی نیست؛ قیمت لیکویید نظری است و لیکویید واقعی به دلیل "
            "نرخ مارجین نگهداری و کارمزد (منتشرنشده در مستندات) زودتر رخ می‌دهد. "
            "ثبت سفارش تعهدی از طریق API طبق بررسی ما غیرفعال است و این ابزار هرگز سفارش نمی‌سازد."
        ),
    }
