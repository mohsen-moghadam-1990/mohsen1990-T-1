"""دستیار استراتژی معامله — ابتدا دو KPI از کاربر، بعد پیشنهاد/اجرای مبتنی بر استراتژی.

جریان محصول طبق درخواست کاربر:
۱) «صفحهٔ اول» با یک گیت سبک، **هر دو KPI استراتژی** را از کاربر می‌خواهد:
   - سود هدف (٪) — Take Profit
   - حداکثر ضرر مجاز (٪) — Stop Loss
   این دو، شاخص‌های استاندارد هر استراتژی معاملاتی‌اند و به مکانیزم‌های واقعیِ
   تأییدشدهٔ صرافی نگاشت می‌شوند: نوع سفارش STOP_LOSS_LIMIT/STOP_LOSS با
   stopPrice در قرارداد معاملات اسپات (پیاده‌سازی‌شده در مرحلهٔ ۴ از کانکتور
   واقعی) و حد سود/حد زیان در وب‌سایت صرافی. مقدار KPI‌ها را خود کاربر وارد
   می‌کند — هیچ مقداری حدس زده نمی‌شود.
۲) «هدف اصلی»: دستیار انجام معاملهٔ برخط بر اساس همان استراتژی —
   دستیار فقط **پیشنهاد** می‌سازد (ورود، حد سود، حد ضرر، نسبت پاداش/ریسک،
   هشدارهای تحلیلی) و اجرا از دو مسیر موجود انجام می‌شود:
   - شبیه‌سازی: موتور paper مرحلهٔ ۳ (بدون کلید)
   - واقعی: فرم سفارش واقعی مرحلهٔ ۴ پر می‌شود و ثبت نهایی **فقط با واژهٔ
     تأیید دقیق «تایید»** همان مسیر قبلی انجام می‌شود — دستیار هرگز خودش
     سفارش واقعی نمی‌زند و مسیر جدیدی برای سفارش باز نمی‌کند.

تغییر جهت (side) بر شاخص‌های موجود و شفاف است (بدون جعبهٔ سیاه):
EMA21 نسبت به EMA50 از app/analysis (کمک‌های موجود) — صعودی → خرید،
نزولی → فروش؛ کاربر می‌تواند جهت را دستی بازنویسی کند.
ذخیره‌گاه KPI فقط فایل محلی gitignore-شده (پیش‌فرض data/strategy.json با
دسترسی ۰۶۰۰ و نوشتن اتمی) است — همان قواعد امنیتی بقیهٔ ماژول‌ها.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

from .analysis import atr, ema
from .common import OkexError, normalize_symbol
from .models import Candle, Pair, Ticker

# محدودهٔ منطقی KPIها — فقط برای جلوگیری از ورود اشتباه؛ مقدار را کاربر تعیین می‌کند
MIN_KPI_PCT = Decimal("0.1")
MAX_KPI_PCT = Decimal("100")

# حاشیهٔ امن سفارش گارد (حد ضرر) — ۰٫۵٪ بدتر از تریگر، برای جلوگیری از خروج نقدشونده‌نشده
GUARD_SLIPPAGE = Decimal("0.005")

# پیش‌فرض نمایشی بودجهٔ هر معاملهٔ شبیه‌سازی — ۱۰٪ موجودی آزاد USDT مجازی
# (پول مجازی است؛ کاربر می‌تواند بودجه را خودش وارد کند)
DEFAULT_PAPER_BUDGET_FRACTION = Decimal("0.10")

REWARD_RISK_MIN = Decimal("1")  # زیر این نسبت، هشدار «پاداش کمتر از ریسک» می‌آید

KPI_LABELS_FA: dict[str, str] = {
    "targetProfitPct": "سود هدف (٪)",
    "maxLossPct": "حداکثر ضرر مجاز (٪)",
}


class _MarketSource(Protocol):
    """رابط منبع داده — اندپوینت‌های عمومی اسپات (GET)؛ pairs برای تیک واقعی مقدار."""

    def ticker(self, symbol: str) -> Ticker: ...
    def candles(self, symbol: str, interval: str, limit: int) -> list[Candle]: ...
    def pairs(self) -> list[Pair]: ...


@dataclass(frozen=True)
class StrategyKPIs:
    """دو KPI استراتژی که کاربر در صفحهٔ اول وارد می‌کند."""

    target_profit_pct: Decimal
    max_loss_pct: Decimal

    def to_dict(self) -> dict[str, Any]:
        return {
            "targetProfitPct": format(self.target_profit_pct.normalize(), "f"),
            "maxLossPct": format(self.max_loss_pct.normalize(), "f"),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StrategyKPIs:
        return cls(
            target_profit_pct=Decimal(str(d["targetProfitPct"])),
            max_loss_pct=Decimal(str(d["maxLossPct"])),
        )


def new_kpis(target_profit_pct: str, max_loss_pct: str) -> StrategyKPIs:
    """اعتبارسنجی دو KPI ورودی کاربر — نامعتبر ValueError می‌دهد."""
    try:
        tp = Decimal(str(target_profit_pct).strip())
        sl = Decimal(str(max_loss_pct).strip())
    except InvalidOperation as exc:
        raise ValueError("KPIها باید عدد باشند") from exc
    for name, value in (("سود هدف", tp), ("حداکثر ضرر", sl)):
        if value <= 0:
            raise ValueError(f"{name} باید مثبت باشد")
        if value < MIN_KPI_PCT or value > MAX_KPI_PCT:
            raise ValueError(
                f"{name} باید بین {MIN_KPI_PCT.normalize()} و {MAX_KPI_PCT.normalize()} درصد باشد"
            )
    return StrategyKPIs(tp, sl)


class StrategyStore:
    """ذخیره‌گاه محلی KPIها — فایل gitignore-شده، نوشتن اتمی، دسترسی ۰۶۰۰."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> StrategyKPIs | None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except (FileNotFoundError, OSError):
            return None
        try:
            data = json.loads(raw)
            return StrategyKPIs.from_dict(data["kpis"])
        except (json.JSONDecodeError, KeyError, ValueError, InvalidOperation):
            return None

    def _write(self, kpis: StrategyKPIs) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"kpis": kpis.to_dict()}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def get(self) -> StrategyKPIs | None:
        with self._lock:
            return self._read()

    def save(self, kpis: StrategyKPIs) -> StrategyKPIs:
        with self._lock:
            self._write(kpis)
        return kpis

    def clear(self) -> bool:
        with self._lock:
            existed = self._read() is not None
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                return existed
        return existed


def tp_sl_prices(entry: Decimal, side: str, kpis: StrategyKPIs) -> tuple[Decimal, Decimal]:
    """قیمت حد سود و حد ضرر از KPIهای کاربر — تک‌منبع حقیقت برای پیشنهاد و پایش.

    لانگ: حد سود بالای ورود و حد ضرر زیر آن؛ شورت برعکس. فرمول شفاف درصدی است
    و در ماژول پایش (مرحلهٔ ۸) هم با همین تابع محاسبه می‌شود تا هر دو جا یک ریاضی داشته باشند.
    """
    if side not in ("long", "short"):
        raise ValueError("جهت فقط long یا short است")
    tp_pct = kpis.target_profit_pct / Decimal("100")
    sl_pct = kpis.max_loss_pct / Decimal("100")
    if side == "long":
        return entry * (Decimal("1") + tp_pct), entry * (Decimal("1") - sl_pct)
    return entry * (Decimal("1") - tp_pct), entry * (Decimal("1") + sl_pct)


def _suggested_side(candles: list[Candle]) -> tuple[str, str]:
    """جهت پیشنهادی از EMA21/EMA50 موجود — شفاف و قابل بازنویسی توسط کاربر."""
    closes = [float(c.close) for c in candles]
    ema21 = ema(closes, 21)
    ema50 = ema(closes, 50)
    if ema21 is None or ema50 is None:
        return "long", "دادهٔ کندل کافی برای EMA نیست — پیش‌فرض خرید"
    if ema21 > ema50:
        return "long", f"روند صعودی (EMA21={ema21:.2f} > EMA50={ema50:.2f})"
    if ema21 < ema50:
        return "short", f"روند نزولی (EMA21={ema21:.2f} < EMA50={ema50:.2f})"
    return "long", "روند خنثی (EMAها برابر) — پیش‌فرض خرید"


def build_proposal(
    provider: _MarketSource,
    symbol: str,
    interval: str,
    kpis: StrategyKPIs,
    side: str | None = None,
    budget_usdt: Decimal | None = None,
    candles_limit: int = 60,
) -> dict[str, Any]:
    """ساخت پیشنهاد معامله بر اساس دو KPI کاربر — فقط GET عمومی؛ هیچ سفارشی نمی‌زند."""
    sym = normalize_symbol(symbol)
    if side is not None and side not in ("long", "short"):
        raise ValueError("جهت فقط long یا short است")
    t = provider.ticker(sym)
    if t.last_price is None:
        raise ValueError("قیمت لحظه‌ای در دسترس نیست")
    candles = provider.candles(sym, interval, candles_limit)
    if len(candles) < 15:
        raise ValueError("تعداد کندل برای تحلیل کم است — بازهٔ دیگری انتخاب کنید")
    auto_side, trend_note = _suggested_side(candles)
    chosen = side or auto_side
    entry = t.last_price
    tp_price, sl_price = tp_sl_prices(entry, chosen, kpis)
    if chosen == "long":
        guard_price = sl_price * (Decimal("1") - GUARD_SLIPPAGE)
        guard_side = "sell"
    else:
        guard_price = sl_price * (Decimal("1") + GUARD_SLIPPAGE)
        guard_side = "buy"
    atr14 = atr(candles, 14)
    atr_pct = (Decimal(str(atr14)) / entry * Decimal("100")) if atr14 else None
    sl_dist_pct = kpis.max_loss_pct
    warnings: list[str] = []
    if atr_pct is not None and sl_dist_pct < atr_pct / Decimal("2"):
        warnings.append(
            f"حد ضرر ({sl_dist_pct.normalize()}٪) تنگ‌تر از نصف نوسان معمول هر کندل "
            f"({atr_pct.quantize(Decimal('0.01'))}٪) است — ریسک خروج زودهنگام دارید"
        )
    ratio = kpis.target_profit_pct / kpis.max_loss_pct
    if ratio < REWARD_RISK_MIN:
        warnings.append(
            f"نسبت پاداش/ریسک {ratio.quantize(Decimal('0.01'))} است — پاداش کمتر از ریسک"
        )
    if chosen == "short":
        warnings.append(
            "فروش/شورت در اسپات یعنی فروش دارایی موجود؛ موقعیت خالی بدون خرید مجدد نمی‌سازد"
        )
    # نقشهٔ سفارش‌ها بر قرارداد واقعی صرافی (مرحلهٔ ۴) و موتور شبیه‌سازی (مرحلهٔ ۳):
    # ورود: MARKET در شبیه‌سازی؛ در واقعی همان مسیر مرحلهٔ ۴ به لیمیت قابل‌اجرا تبدیل می‌کند
    # حد ضرر: STOP_LIMIT (شبیه‌سازی) / STOP_LOSS_LIMIT (واقعی) با stopPrice — تأییدشده
    proposal: dict[str, Any] = {
        "symbol": sym,
        "interval": interval,
        "side": chosen,
        "sideFa": "خرید (لانگ)" if chosen == "long" else "فروش (شورت)",
        "sideAuto": auto_side,
        "trendNote": trend_note,
        "kpi": kpis.to_dict(),
        "kpiLabelsFa": KPI_LABELS_FA,
        "entryPrice": format(entry, "f"),
        "lastPrice": format(entry, "f"),
        "tpPrice": format(tp_price, "f"),
        "slPrice": format(sl_price, "f"),
        "targetProfitPct": float(kpis.target_profit_pct),
        "maxLossPct": float(kpis.max_loss_pct),
        "rewardRiskRatio": float(ratio.quantize(Decimal("0.01"))),
        "atr14": atr14,
        "atrPct": float(atr_pct.quantize(Decimal("0.0001"))) if atr_pct is not None else None,
        "guardOrderPlan": {
            "entryTypePaper": "MARKET",
            "entryTypeLive": "MARKET (در مرحلهٔ ۴ به لیمیت قابل‌اجرا تبدیل می‌شود)",
            "stopTypePaper": "STOP_LIMIT",
            "stopTypeLive": "STOP_LOSS_LIMIT",
            "stopSide": guard_side,
            "stopPrice": format(sl_price, "f"),
            "guardPrice": format(guard_price, "f"),
        },
        "warnings": warnings,
        "readOnly": True,
        "confirmWordRequired": "تایید",
        "disclaimer": (
            "دستیار فقط پیشنهاد می‌دهد؛ اجرای واقعی فقط از فرم سفارش واقعی مرحلهٔ ۴ و "
            "با واژهٔ تأیید دقیق «تایید» انجام می‌شود. این تحلیل توصیهٔ معاملاتی نیست."
        ),
    }
    if budget_usdt is not None:
        if budget_usdt <= 0:
            raise ValueError("بودجه باید مثبت باشد")
        # «بودجه» = مبلغ سفارش (notional)؛ مقدار = بودجه ÷ قیمت ورود، رُند به تیک واقعی جفت
        qty = budget_usdt / entry
        tick = _quantity_tick(provider, sym)
        if tick:
            qty = (qty / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
        proposal["budgetUsdt"] = format(budget_usdt, "f")
        proposal["suggestedQty"] = format(qty, "f")
        proposal["quantityTick"] = format(tick, "f") if tick else None
    return proposal


def _quantity_tick(provider: _MarketSource, symbol: str) -> Decimal | None:
    """تیک واقعی مقدار از اندپوینت عمومی pairs — در دسترس‌نبودن، مانع پیشنهاد نیست."""
    try:
        for pair in provider.pairs():
            if pair.symbol == symbol:
                return pair.quantity_tick
    except OkexError:
        return None
    return None


def paper_entry_qty(engine: Any, proposal: dict[str, Any], budget_usdt: Decimal | None) -> Decimal:
    """مقدار ورود برای شبیه‌سازی — بودجهٔ کاربر یا ۱۰٪ موجودی آزاد مجازی (پیش‌فرض نمایشی)."""
    if budget_usdt is not None:
        if budget_usdt <= 0:
            raise ValueError("بودجه باید مثبت باشد")
        budget = budget_usdt
    else:
        account = engine.account(refresh=True)
        free = Decimal(str(account.get("balances", {}).get("USDT", {}).get("free", "0")))
        budget = (free * DEFAULT_PAPER_BUDGET_FRACTION).quantize(Decimal("0.01"))
    entry = Decimal(str(proposal["entryPrice"]))
    if entry <= 0:
        raise ValueError("قیمت ورود نامعتبر است")
    qty = budget / entry
    return qty.quantize(Decimal("0.000001"))


def now_ms() -> int:
    return int(time.time() * 1000)
