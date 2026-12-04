"""سرویس معاملهٔ واقعی اسپات — فقط با تأیید دستی صریح کاربر.

قواعد ایمنی (قابل‌چک در آزمون‌ها):
- هر عمل ثبت/لغو باید واژهٔ تأیید دقیق «تایید» را در بدنه بگیرد؛ در غیر این صورت
  حتی یک درخواست HTTP هم به صرافی زده نمی‌شود.
- MARKET به‌صورت «لیمیت قابل‌اجرا» از بهترین قیمت دفتر زنده ارسال می‌شود — چون
  واحد سفارش MARKET در مستندات صرافی مبهم است و کانکتور واقعی هم همین کار را می‌کند.
- پیش از ارسال، سفارش با محدودیت‌های واقعی جفت (تیک/ناتینال/نوع مجاز/isTrade)
  اعتبارسنجی می‌شود؛ اعتبارسنجی هم قبل از هر درخواست HTTP است.
- هر عمل واقعی در لاگ حسابرسی محلی (data/live_audit.jsonl — gitignore شده) ثبت
  می‌شود؛ لاگ هرگز شامل کلید/رمز نیست.
- در حالت نمایشی (OKEX_DEMO=1) معاملهٔ واقعی مطلقاً غیرفعال است.
"""

from __future__ import annotations

import json
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from .common import normalize_symbol
from .paper.engine import floor_to_tick, is_multiple
from .paper.models import PaperOrderRejected
from .trade import OkexTradeClient, generate_client_order_id

CONFIRM_WORD = "تایید"

# سقف جابه‌جایی قیمت برای تبدیل مارکت به لیمیت قابل‌اجرا (الگوی کانکتور: عبور از بهترین قیمت)
MARKETABLE_CAP_PCT = Decimal("1")  # ۱٪ فراتر از بهترین قیمت

ORDER_TYPES_IN = ("LIMIT", "MARKET", "STOP_LIMIT", "STOP_MARKET")


class LiveOrderRejected(PaperOrderRejected):
    """عمل واقعی رد شد — یا اعتبارسنجی محلی یا نبود تأیید دستی."""


class _PairsSource:
    """حداقل رابط منبع داده برای اعتبارسنجی و دفتر سفارش (فقط مسیرهای عمومی)."""


class LiveOrderService:
    """لایهٔ ایمنی روی OkexTradeClient: اعتبارسنجی محلی + تأیید دستی + حسابرسی."""

    demo = False

    def __init__(
        self,
        trade: OkexTradeClient,
        provider: Any,
        audit_path: Path | str = "data/live_audit.jsonl",
    ) -> None:
        self.trade = trade
        self.provider = provider
        self.audit_path = Path(audit_path)

    # ---------------- ابزار ----------------
    def _find_pair(self, symbol: str) -> Any:
        sym = normalize_symbol(symbol)
        for pair in self.provider.pairs():
            if pair.symbol == sym:
                return pair
        raise LiveOrderRejected(f"نماد {symbol} در فهرست جفت‌ارزهای صرافی یافت نشد")

    def _audit(self, action: str, payload: dict[str, Any], result: dict[str, Any] | str) -> None:
        """ثبت رویداد واقعی در لاگ محلی — بدون هیچ کلید/رمز."""
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            row = {
                "timeMs": int(time.time() * 1000),
                "action": action,
                "payload": payload,
                "result": result
                if isinstance(result, str)
                else json.dumps(result, ensure_ascii=False)[:400],
            }
            with self.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass  # حسابرسی هرگز نباید عمل را بشکند؛ تلاش می‌شود ولی خطای فایل بحرانی نیست

    def _require_confirm(self, confirm: str | None, action: str) -> None:
        if (confirm or "").strip() != CONFIRM_WORD:
            self._audit("rejected_no_confirm", {"action": action}, "بدون تأیید دستی صریح رد شد")
            raise LiveOrderRejected(
                f"برای {action} باید تأیید دستی صریح بدهید (بدنهٔ درخواست باید confirm دقیقاً «{CONFIRM_WORD}» باشد)"
            )

    def _validate(
        self,
        symbol: str,
        side: str,
        order_type: str,
        qty: Decimal,
        price: Decimal | None,
        stop_price: Decimal | None,
    ) -> tuple[Any, Decimal]:
        """اعتبارسنجی کامل محلی با شرایط واقعی صرافی — قبل از هر HTTP."""
        if side not in ("buy", "sell"):
            raise LiveOrderRejected("جهت سفارش باید buy یا sell باشد")
        if order_type not in ORDER_TYPES_IN:
            raise LiveOrderRejected(f"نوع سفارش نامعتبر است: {order_type}")
        pair = self._find_pair(symbol)
        if pair.is_trade is False:
            raise LiveOrderRejected(f"جفت‌ارز {pair.symbol} طبق دادهٔ صرافی غیرقابل معامله است")
        if order_type != "MARKET" and order_type not in pair.order_types:
            raise LiveOrderRejected(
                f"نوع سفارش {order_type} برای {pair.symbol} پشتیبانی نمی‌شود "
                f"(انواع مجاز طبق صرافی: {', '.join(pair.order_types) or '—'})"
            )
        if pair.quantity_tick is None:
            raise LiveOrderRejected(f"تیک مقدار برای {pair.symbol} در دادهٔ صرافی نیست")
        qty_floored = floor_to_tick(qty, pair.quantity_tick)
        if qty_floored <= 0:
            raise LiveOrderRejected("مقدار پس از گردش به تیک صرافی صفر شد")
        if order_type in ("LIMIT", "STOP_LIMIT"):
            if price is None or price <= 0:
                raise LiveOrderRejected("برای سفارش لیمیت، قیمت الزامی است")
            if pair.price_tick is not None and not is_multiple(price, pair.price_tick):
                raise LiveOrderRejected(f"قیمت باید مضرب تیک قیمت صرافی باشد ({pair.price_tick})")
        if order_type in ("STOP_LIMIT", "STOP_MARKET"):
            if stop_price is None or stop_price <= 0:
                raise LiveOrderRejected("برای سفارش استاپ، قیمت توقف الزامی است")
            if pair.price_tick is not None and not is_multiple(stop_price, pair.price_tick):
                raise LiveOrderRejected(
                    f"قیمت توقف باید مضرب تیک قیمت صرافی باشد ({pair.price_tick})"
                )
        return pair, qty_floored

    def _marketable_cap(self, symbol: str, side: str) -> Decimal:
        """قیمت سقف/کف لیمیت قابل‌اجرا از دفتر زندهٔ عمومی (الگوی کانکتور)."""
        book = self.provider.order_book(symbol, 5)
        if side == "buy" and book.asks:
            best_ask: Decimal = book.asks[0][0]
            return (best_ask * (Decimal("100") + MARKETABLE_CAP_PCT) / Decimal("100")).quantize(
                best_ask
            )
        if side == "sell" and book.bids:
            best_bid: Decimal = book.bids[0][0]
            return (best_bid * (Decimal("100") - MARKETABLE_CAP_PCT) / Decimal("100")).quantize(
                best_bid
            )
        raise LiveOrderRejected("دفتر سفارش خالی است؛ سفارش مارکت ممکن نیست")

    # ---------------- عملیات ----------------
    def preview(
        self,
        symbol: str,
        side: str,
        order_type: str,
        qty: Decimal | str,
        price: Decimal | str | None = None,
        stop_price: Decimal | str | None = None,
    ) -> dict[str, Any]:
        """اعتبارسنجی کامل بدون ارسال به صرافی — خروجی برای نمایش به کاربر."""
        qty_d = Decimal(str(qty))
        price_d = Decimal(str(price)) if price is not None else None
        stop_d = Decimal(str(stop_price)) if stop_price is not None else None
        pair, qty_floored = self._validate(
            normalize_symbol(symbol), side, order_type, qty_d, price_d, stop_d
        )
        notional_hint: Decimal | None = None
        cap: Decimal | None = None
        if order_type == "MARKET":
            cap = self._marketable_cap(pair.symbol, side)
            notional_hint = qty_floored * cap
        elif price_d is not None:
            notional_hint = qty_floored * price_d
        if (
            notional_hint is not None
            and pair.min_notional is not None
            and notional_hint < pair.min_notional
        ):
            raise LiveOrderRejected(
                f"ارزش سفارش ({notional_hint} {pair.quote}) کمتر از حد مجاز صرافی است (minNotional={pair.min_notional})"
            )
        if (
            notional_hint is not None
            and pair.max_notional is not None
            and notional_hint > pair.max_notional
        ):
            raise LiveOrderRejected(
                f"ارزش سفارش ({notional_hint} {pair.quote}) بیشتر از حد مجاز صرافی است (maxNotional={pair.max_notional})"
            )
        return {
            "symbol": pair.symbol,
            "side": side,
            "type": order_type,
            "qty": format(qty_floored, "f"),
            "price": format(price_d, "f") if price_d is not None else None,
            "stopPrice": format(stop_d, "f") if stop_d is not None else None,
            "marketableCap": format(cap, "f") if cap is not None else None,
            "notionalHint": format(notional_hint, "f") if notional_hint is not None else None,
            "quote": pair.quote,
            "minNotional": format(pair.min_notional, "f")
            if pair.min_notional is not None
            else None,
            "maxNotional": format(pair.max_notional, "f")
            if pair.max_notional is not None
            else None,
            "confirmWord": CONFIRM_WORD,
            "warning": "این یک سفارش واقعی روی حساب صرافی شماست؛ پس از تأیید قابل بازگشت نیست.",
        }

    def execute(
        self,
        symbol: str,
        side: str,
        order_type: str,
        qty: Decimal | str,
        price: Decimal | str | None = None,
        stop_price: Decimal | str | None = None,
        confirm: str | None = None,
    ) -> dict[str, Any]:
        """ثبت سفارش واقعی — فقط با واژهٔ تأیید دقیق؛ هر عمل در حسابرسی ثبت می‌شود."""
        if bool(getattr(self.provider, "demo", False)):
            raise LiveOrderRejected("در حالت نمایشی معاملهٔ واقعی مطلقاً غیرفعال است")
        self._require_confirm(confirm, "ثبت سفارش واقعی")
        preview = self.preview(symbol, side, order_type, qty, price, stop_price)  # اعتبارسنجی کامل
        client_order_id = generate_client_order_id()
        try:
            if order_type == "MARKET":
                # درس واقعی مستندات: واحد MARKET مبهم است → لیمیت قابل‌اجرا از بهترین قیمت
                cap = Decimal(preview["marketableCap"])
                answer = self.trade.place_limit(
                    preview["symbol"],
                    side,
                    Decimal(preview["qty"]),
                    cap,
                    order_type="LIMIT",
                    client_order_id=client_order_id,
                )
            else:
                answer = self.trade.place_limit(
                    preview["symbol"],
                    side,
                    Decimal(preview["qty"]),
                    Decimal(preview["price"] or "0"),
                    order_type=order_type,
                    stop_price=Decimal(preview["stopPrice"])
                    if preview["stopPrice"] is not None
                    else None,
                    client_order_id=client_order_id,
                )
        except PaperOrderRejected:
            raise
        self._audit(
            "placed_order",
            {
                k: preview[k]
                for k in ("symbol", "side", "type", "qty", "price", "stopPrice", "marketableCap")
            },
            answer,
        )
        return {
            "ok": True,
            "clientOrderId": client_order_id,
            "exchange": answer,
            "preview": preview,
        }

    def cancel(self, symbol: str, order_id: str, confirm: str | None = None) -> dict[str, Any]:
        if bool(getattr(self.provider, "demo", False)):
            raise LiveOrderRejected("در حالت نمایشی معاملهٔ واقعی مطلقاً غیرفعال است")
        self._require_confirm(confirm, "لغو سفارش واقعی")
        sym = normalize_symbol(symbol)
        try:
            answer = self.trade.cancel(sym, order_id)
        except PaperOrderRejected:
            raise
        self._audit("cancelled_order", {"symbol": sym, "orderId": order_id}, answer)
        return {"ok": True, "exchange": answer}

    def balances_view(self) -> dict[str, Any]:
        """موجودی واقعی حساب صرافی (فقط‌خواندنی) — از GET /hapi/v1/spot/wallet."""
        balances = self.trade.balances()
        return {
            "balances": [
                {
                    "asset": asset,
                    "balance": format(balance, "f"),
                    "frozen": format(frozen, "f"),
                    "free": format(balance, "f"),
                }
                for asset, (balance, frozen) in sorted(balances.items())
            ],
            "note": "طبق تفسیر کانکتور بررسی‌شده، «balance» موجودی قابل استفاده فرض شده است (مستندات تفاوت با frozen را شفاف نکرده).",
        }

    def orders_view(self, symbol: str | None = None, limit: int = 50) -> dict[str, Any]:
        sym = normalize_symbol(symbol) if symbol else None
        if sym is not None:
            self._find_pair(sym)  # اعتبارسنجی وجود نماد
        return {
            "open": self.trade.open_orders(sym),
            "history": self.trade.order_history(sym, limit) if sym else [],
        }
