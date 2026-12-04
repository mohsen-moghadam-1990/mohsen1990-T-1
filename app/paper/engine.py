"""موتور شبیه‌سازی معامله — کیف پول مجازی با پر شدن بر اساس دفتر سفارش زنده.

قواعد واقعی ملاک (بدون حدس):
- محدودیت‌های هر جفت از اندپوینت عمومی «pairs» صرافی خوانده می‌شود (priceTick،
  quantityTick، minNotional، maxNotional، orderTypes، isTrade).
- سفارش مارکت در دفتر سفارش زنده «قدم می‌زند» (مطابق تعریف فرکوین‌ترید: مارکت مطمئن
  پر می‌شود و بسته به حجم، قیمت را جابه‌جا می‌کند)؛ اگر عمق کافی نبود رد می‌شود.
- سفارش لیمیت فقط در قیمت لیمیت یا بهتر پر می‌شود؛ در غیر این صورت باز می‌ماند
  و در هر «بروزرسانی» با دفتر زنده چک می‌شود (پر شدن جزئی واقعی‌نما).
- استاپ‌ها بر اساس آخرین قیمت واقعی (ticker.lastPrice) فعال می‌شوند و به
  LIMIT یا MARKET تبدیل می‌شوند.
- کارمزد قابل تنظیم است؛ پیش‌فرض صفر — جدول کارمزد اوکی‌اکسچنج در مستندات عمومی
  منتشر نشده، پس چیزی حدس زده نمی‌شود (متغیر OKEX_PAPER_FEE_PCT).
- فقط اسپات و فقط لانگ (واقعیت صرافی‌های ایرانی: بدون شورت؛ سفارش تعهدی هم
  طبق مستندات غیرفعال است).
- موجودی قفل‌شدهٔ هر سفارش روی خود سفارش ثبت می‌شود تا در لغو/پر شدن کامل
  دقیقاً و بدون باقی‌مانده آزاد شود.
- اتمیک بودن تراکنش: هر «inner» یک کپی زنده از موجودی می‌سازد، تغییر می‌دهد و در
  انتها با _sync_balances به state برمی‌گرداند؛ اگر وسط کار خطا رد شود، هیچ
  تغییری ذخیره نمی‌شود (رفتار ردّ سفارش واقعی).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from decimal import ROUND_DOWN, Decimal
from typing import Any, Protocol

from ..common import normalize_symbol
from ..models import Pair
from .models import (
    STATE_VERSION,
    STATUS_CANCELED,
    STATUS_FILLED,
    STATUS_OPEN,
    STATUS_REJECTED,
    Balance,
    PaperFill,
    PaperOrder,
    PaperOrderRejected,
)
from .store import PaperStore

ZERO = Decimal("0")
ONE = Decimal("1")

# ضریب ایمنی قفل موجودی برای STOP_MARKET خرید (لغزش احتمالی مارکت بعد از تریگر)
STOP_LOCK_BUFFER = Decimal("1.05")

SEED_CURRENCIES = ("USDT", "IRT")


class _MarketSource(Protocol):
    """حداقل رابط مورد نیاز موتور — فقط اندپوینت‌های عمومی."""

    def pairs(self) -> list[Pair]: ...
    def ticker(self, symbol: str) -> Any: ...
    def order_book(self, symbol: str, limit: int) -> Any: ...


def floor_to_tick(value: Decimal, tick: Decimal) -> Decimal:
    """گرد کردن به پایین به مضرب تیک (رفتار واقعی صرافی)."""
    if tick <= 0:
        return value
    steps = (value / tick).to_integral_value(rounding=ROUND_DOWN)
    return steps * tick


def is_multiple(value: Decimal, tick: Decimal) -> bool:
    """آیا مقدار مضرب دقیق تیک است؟"""
    if tick <= 0:
        return True
    ratio = value / tick
    return abs(ratio - ratio.to_integral_value(rounding=ROUND_DOWN)) < Decimal("1e-12")


class PaperEngine:
    """موتور شبیه‌سازی: سفارش کاغذی + کیف پول مجازی + پر شدن با دادهٔ زندهٔ عمومی."""

    demo = False  # خروجی شبیه‌سازی مستقل از منبع دادهٔ بازار (واقعی یا نمایشی) است

    def __init__(
        self,
        provider: _MarketSource,
        store: PaperStore,
        *,
        fee_pct: float = 0.0,
        start_usdt: Decimal = Decimal("1000"),
        start_irt: Decimal = Decimal("500000000"),
        clock: Callable[[], int] | None = None,
    ) -> None:
        self.provider = provider
        self.store = store
        self.fee_rate = Decimal(str(max(0.0, fee_pct))) / Decimal("100")
        self.start_usdt = start_usdt
        self.start_irt = start_irt
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---------------- ابزارهای داخلی ----------------
    def _now(self) -> int:
        return int(self._clock())

    def _ensure_seed(self, state: dict[str, Any]) -> None:
        balances = state.setdefault("balances", {})
        if not balances:
            balances["USDT"] = {"free": format(self.start_usdt, "f"), "locked": "0"}
            balances["IRT"] = {"free": format(self.start_irt, "f"), "locked": "0"}
        state.setdefault("orders", [])
        state.setdefault("counter", 0)
        state.setdefault("realizedPnl", {})
        state.setdefault("costBasis", {})
        state.setdefault("version", STATE_VERSION)

    def _balances(self, state: dict[str, Any]) -> dict[str, Balance]:
        return PaperStore.balances_from_state(state)

    @staticmethod
    def _sync_balances(state: dict[str, Any], balances: dict[str, Balance]) -> None:
        """نوشتن تغییرات موجودی برکتهای زنده به state (در پایان هر تراکنش)."""
        state["balances"] = {
            currency: {"free": format(bal.free, "f"), "locked": format(bal.locked, "f")}
            for currency, bal in balances.items()
            if bal.free != ZERO or bal.locked != ZERO
        }

    def _bal(self, balances: dict[str, Balance], currency: str) -> Balance:
        return balances.setdefault(currency, Balance())

    def _find_pair(self, symbol: str) -> Pair:
        for pair in self.provider.pairs():
            if pair.symbol == symbol:
                return pair
        raise PaperOrderRejected(f"نماد {symbol} در فهرست جفت‌ارزهای صرافی یافت نشد")

    def _validate_type(self, pair: Pair, order_type: str) -> None:
        if pair.is_trade is False:
            raise PaperOrderRejected(f"جفت‌ارز {pair.symbol} طبق دادهٔ صرافی غیرقابل معامله است")
        if order_type not in pair.order_types:
            raise PaperOrderRejected(
                f"نوع سفارش {order_type} برای {pair.symbol} پشتیبانی نمی‌شود "
                f"(انواع مجاز طبق صرافی: {', '.join(pair.order_types) or '—'})"
            )

    def _check_notional(self, pair: Pair, notional: Decimal) -> None:
        if pair.min_notional is not None and notional < pair.min_notional:
            raise PaperOrderRejected(
                f"ارزش سفارش ({notional} {pair.quote}) کمتر از حد مجاز صرافی است "
                f"(minNotional={pair.min_notional})"
            )
        if pair.max_notional is not None and notional > pair.max_notional:
            raise PaperOrderRejected(
                f"ارزش سفارش ({notional} {pair.quote}) بیشتر از حد مجاز صرافی است "
                f"(maxNotional={pair.max_notional})"
            )

    # ---------------- پر شدن مارکت ----------------
    def _walk_book(
        self, levels: list[tuple[Decimal, Decimal]], qty: Decimal, price_cap: Decimal | None
    ) -> tuple[Decimal, Decimal] | None:
        """رفتن در دفتر سفارش؛ خروجی (مقدار پر شده، ارزش ناخالص) یا None اگر عمق کافی نبود."""
        remaining = qty
        notional = ZERO
        for price, level_qty in levels:
            if price_cap is not None and price > price_cap:
                break
            take = min(remaining, level_qty)
            notional += take * price
            remaining -= take
            if remaining <= 0:
                break
        if remaining > 0:
            return None
        return qty, notional

    def _execute_market(
        self, balances: dict[str, Balance], state: dict[str, Any], order: PaperOrder, book: Any
    ) -> PaperFill:
        """اجرای مارکت با رفتن در دفتر زنده؛ تسویه از موجودی آزاد؛ خطا → PaperOrderRejected."""
        if order.side == "buy":
            walked = self._walk_book(list(book.asks), order.qty, None)
            if walked is None:
                raise PaperOrderRejected("عمق دفتر سفارش برای این حجم کافی نیست (سفارش مارکت)")
            _, gross = walked
            fee = gross * self.fee_rate
            total = gross + fee
            quote_bal = self._bal(balances, order.quote)
            if quote_bal.free < total:
                raise PaperOrderRejected(
                    f"موجودی {order.quote} کافی نیست (نیاز: {total}، موجود: {quote_bal.free})"
                )
            quote_bal.free -= total
            self._bal(balances, order.base).free += order.qty
            fill = PaperFill(
                order_id=order.id,
                symbol=order.symbol,
                side="buy",
                price=gross / order.qty,
                qty=order.qty,
                notional=gross,
                fee=fee,
                time_ms=self._now(),
            )
            self._apply_buy_basis(state, order, fill)
            return fill
        walked = self._walk_book(list(book.bids), order.qty, None)
        if walked is None:
            raise PaperOrderRejected("عمق دفتر سفارش برای این حجم کافی نیست (سفارش مارکت)")
        _, gross = walked
        fee = gross * self.fee_rate
        base_bal = self._bal(balances, order.base)
        if base_bal.free < order.qty:
            raise PaperOrderRejected(
                f"موجودی {order.base} کافی نیست (نیاز: {order.qty}، موجود: {base_bal.free})"
            )
        base_bal.free -= order.qty
        self._bal(balances, order.quote).free += gross - fee
        fill = PaperFill(
            order_id=order.id,
            symbol=order.symbol,
            side="sell",
            price=gross / order.qty,
            qty=order.qty,
            notional=gross,
            fee=fee,
            time_ms=self._now(),
        )
        self._apply_sell_realized(state, order, fill)
        return fill

    def _apply_buy_basis(self, state: dict[str, Any], order: PaperOrder, fill: PaperFill) -> None:
        """به‌روزرسانی مبنای هزینهٔ دارایی (قیمت میانگین، شامل کارمزد) پس از خرید."""
        basis = state.setdefault("costBasis", {})
        key = f"{order.base}|{order.quote}"
        row = basis.setdefault(key, {"qty": "0", "basis": "0"})
        row["qty"] = format(Decimal(row["qty"]) + fill.qty, "f")
        row["basis"] = format(Decimal(row["basis"]) + fill.notional + fill.fee, "f")

    def _apply_sell_realized(
        self, state: dict[str, Any], order: PaperOrder, fill: PaperFill
    ) -> None:
        """PnL محقق‌شده = عائد خالص − مبنای هزینهٔ ردیابی‌شده (دارایی بدون مبنای شبیه‌سازی → مبنای صفر)."""
        basis = state.setdefault("costBasis", {})
        key = f"{order.base}|{order.quote}"
        realized = state.setdefault("realizedPnl", {})
        pnl_book = Decimal(realized.setdefault(order.quote, "0"))
        net = fill.notional - fill.fee
        cost_part = ZERO
        row = basis.get(key)
        if row is not None:
            tracked_qty = Decimal(row["qty"])
            tracked_basis = Decimal(row["basis"])
            if tracked_qty > 0:
                matched = min(fill.qty, tracked_qty)
                cost_part = (tracked_basis / tracked_qty) * matched
                row["qty"] = format(tracked_qty - matched, "f")
                row["basis"] = format(max(ZERO, tracked_basis - cost_part), "f")
        realized[order.quote] = format(pnl_book + net - cost_part, "f")

    # ---------------- سفارش لیمیت ----------------
    def _lock_for_open_order(
        self, balances: dict[str, Balance], order: PaperOrder, est_price: Decimal
    ) -> None:
        """قفل موجودی برای سفارش باز (بدترین حالت + کارمزد)؛ مقدار دقیق روی سفارش ثبت می‌شود."""
        if order.side == "buy":
            needed = order.qty * est_price * (ONE + self.fee_rate)
            quote_bal = self._bal(balances, order.quote)
            if quote_bal.free < needed:
                raise PaperOrderRejected(
                    f"موجودی {order.quote} کافی نیست (نیاز: {needed}، موجود: {quote_bal.free})"
                )
            quote_bal.free -= needed
            quote_bal.locked += needed
            order.locked_quote = needed
        else:
            base_bal = self._bal(balances, order.base)
            if base_bal.free < order.qty:
                raise PaperOrderRejected(
                    f"موجودی {order.base} کافی نیست (نیاز: {order.qty}، موجود: {base_bal.free})"
                )
            base_bal.free -= order.qty
            base_bal.locked += order.qty
            order.locked_base = order.qty

    def _fill_limit_chunk(
        self,
        balances: dict[str, Balance],
        state: dict[str, Any],
        order: PaperOrder,
        level_price: Decimal,
        qty: Decimal,
    ) -> PaperFill:
        """پر شدن بخشی از سفارش لیمیت در قیمت لیمیت یا بهتر؛ تسویه از موجودی قفل‌شده."""
        notional = level_price * qty
        fee = notional * self.fee_rate
        if order.side == "buy":
            cost = qty * level_price * (ONE + self.fee_rate)
            released = min(cost, order.locked_quote)
            order.locked_quote -= released
            quote_bal = self._bal(balances, order.quote)
            quote_bal.locked = max(ZERO, quote_bal.locked - released)
            self._bal(balances, order.base).free += qty
            self._apply_buy_basis(
                state,
                order,
                PaperFill(
                    order_id=order.id,
                    symbol=order.symbol,
                    side="buy",
                    price=level_price,
                    qty=qty,
                    notional=notional,
                    fee=fee,
                    time_ms=self._now(),
                ),
            )
        else:
            released = min(qty, order.locked_base)
            order.locked_base -= released
            base_bal = self._bal(balances, order.base)
            base_bal.locked = max(ZERO, base_bal.locked - released)
            self._bal(balances, order.quote).free += notional - fee
            self._apply_sell_realized(
                state,
                order,
                PaperFill(
                    order_id=order.id,
                    symbol=order.symbol,
                    side="sell",
                    price=level_price,
                    qty=qty,
                    notional=notional,
                    fee=fee,
                    time_ms=self._now(),
                ),
            )
        return PaperFill(
            order_id=order.id,
            symbol=order.symbol,
            side=order.side,
            price=level_price,
            qty=qty,
            notional=notional,
            fee=fee,
            time_ms=self._now(),
        )

    def _try_fill_resting_limit(
        self, balances: dict[str, Balance], state: dict[str, Any], order: PaperOrder, book: Any
    ) -> None:
        """چک سفارش لیمیت باز با دفتر زنده: پر شدن جزئی/کامل در قیمت لیمیت یا بهتر."""
        if order.price is None:
            return
        levels = list(book.asks) if order.side == "buy" else list(book.bids)
        remaining = order.qty - sum(f.qty for f in order.fills)
        for price, level_qty in levels:
            if remaining <= 0:
                break
            crossed = price <= order.price if order.side == "buy" else price >= order.price
            if not crossed:
                break  # asks صعودی و bids نزولی مرتب‌اند؛ بعد از اولین سطح غیرکراس ادامه بی‌فایده است
            take = min(remaining, level_qty)
            fill = self._fill_limit_chunk(balances, state, order, price, take)
            order.fills.append(fill)
            remaining -= take
        filled_qty = sum(f.qty for f in order.fills)
        order.updated_at_ms = self._now()
        if filled_qty >= order.qty:
            gross = sum((f.notional for f in order.fills), ZERO)
            order.status = STATUS_FILLED
            order.avg_fill_price = gross / order.qty
            order.fee_paid = sum((f.fee for f in order.fills), ZERO)
            if order.side == "buy" and order.locked_quote > ZERO:
                # باقی‌ماندهٔ قفل (اگر قیمت‌های پر شدن بهتر از لیمیت بود) به آزاد برگردد
                self._release_to_free(balances, order.quote, order.locked_quote)
                order.locked_quote = ZERO
        elif order.fills:
            order.status = STATUS_OPEN

    def _release_to_free(
        self, balances: dict[str, Balance], currency: str, amount: Decimal
    ) -> None:
        """بازگرداندن موجودی قفل‌شده به «آزاد» (لغو سفارش، پر شدن کامل با قیمت بهتر، رد پس از تریگر)."""
        bal = self._bal(balances, currency)
        bal.locked = max(ZERO, bal.locked - amount)
        bal.free += amount

    def _release_order_locks(self, balances: dict[str, Balance], order: PaperOrder) -> None:
        """آزادسازی کامل قفل‌های ثبت‌شده روی سفارش (لغو یا رد پس از تریگر)."""
        if order.locked_quote > 0:
            self._release_to_free(balances, order.quote, order.locked_quote)
            order.locked_quote = ZERO
        if order.locked_base > 0:
            self._release_to_free(balances, order.base, order.locked_base)
            order.locked_base = ZERO

    def _relock_to_free(self, balances: dict[str, Balance], order: PaperOrder) -> None:
        """قبل از اجرای مارکتِ استاپ: قفل به «آزاد» برمی‌گردد تا تسویه از free انجام شود."""
        if order.locked_quote > 0:
            self._release_to_free(balances, order.quote, order.locked_quote)
            order.locked_quote = ZERO
        if order.locked_base > 0:
            self._release_to_free(balances, order.base, order.locked_base)
            order.locked_base = ZERO

    # ---------------- API موتور ----------------
    def place_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        qty: Decimal | str | float,
        price: Decimal | str | float | None = None,
        stop_price: Decimal | str | float | None = None,
    ) -> PaperOrder:
        """ثبت سفارش شبیه‌سازی‌شده؛ نقض شرایط واقعی صرافی → PaperOrderRejected (سفارش ثبت نمی‌شود)."""
        if side not in ("buy", "sell"):
            raise PaperOrderRejected("جهت سفارش باید buy یا sell باشد")
        if order_type not in ("LIMIT", "MARKET", "STOP_LIMIT", "STOP_MARKET"):
            raise PaperOrderRejected("نوع سفارش نامعتبر است")
        sym = normalize_symbol(symbol)
        base, _, quote = sym.partition("-")

        def inner(state: dict[str, Any]) -> PaperOrder:
            self._ensure_seed(state)
            pair = self._find_pair(sym)
            self._validate_type(pair, order_type)

            qty_d = floor_to_tick(Decimal(str(qty)), pair.quantity_tick or ZERO)
            if qty_d <= 0:
                raise PaperOrderRejected("مقدار پس از گردش به تیکِ صرافی صفر شد")
            price_d = Decimal(str(price)) if price is not None else None
            stop_d = Decimal(str(stop_price)) if stop_price is not None else None
            if order_type in ("LIMIT", "STOP_LIMIT"):
                if price_d is None or price_d <= 0:
                    raise PaperOrderRejected("برای سفارش لیمیت، قیمت الزامی است")
                if pair.price_tick is not None and not is_multiple(price_d, pair.price_tick):
                    raise PaperOrderRejected(
                        f"قیمت باید مضرب تیک قیمت صرافی باشد ({pair.price_tick})"
                    )
            if order_type in ("STOP_LIMIT", "STOP_MARKET"):
                if stop_d is None or stop_d <= 0:
                    raise PaperOrderRejected("برای سفارش استاپ، قیمت توقف الزامی است")
                if pair.price_tick is not None and not is_multiple(stop_d, pair.price_tick):
                    raise PaperOrderRejected(
                        f"قیمت توقف باید مضرب تیک قیمت صرافی باشد ({pair.price_tick})"
                    )

            balances = self._balances(state)
            order = PaperOrder(
                id=f"P-{int(state['counter']) + 1:05d}",
                symbol=sym,
                side=side,
                type=order_type,
                qty=qty_d,
                price=price_d,
                stop_price=stop_d,
                quote=quote,
                base=base,
                created_at_ms=self._now(),
                updated_at_ms=self._now(),
            )

            if order_type == "MARKET":
                book = self.provider.order_book(sym, 100)
                est_price: Decimal | None = (
                    book.asks[0][0]
                    if side == "buy" and book.asks
                    else book.bids[0][0]
                    if book.bids
                    else None
                )
                if est_price is None:
                    raise PaperOrderRejected("دفتر سفارش خالی است؛ سفارش مارکت ممکن نیست")
                self._check_notional(pair, qty_d * est_price)
                fill = self._execute_market(balances, state, order, book)
                order.fills = [fill]
                order.status = STATUS_FILLED
                order.avg_fill_price = fill.price
                order.fee_paid = fill.fee
            elif order_type == "LIMIT":
                assert price_d is not None  # بالاتر اعتبارسنجی شده
                self._check_notional(pair, qty_d * price_d)
                self._lock_for_open_order(balances, order, price_d)
                book = self.provider.order_book(sym, 100)
                self._try_fill_resting_limit(balances, state, order, book)
                if not order.fills:
                    order.status = STATUS_OPEN
            else:  # STOP_LIMIT / STOP_MARKET — قفل محتاطانه؛ اجرا بعد از تریگر
                stop_est: Decimal = (
                    price_d
                    if price_d is not None
                    else (stop_d * STOP_LOCK_BUFFER if stop_d is not None else ZERO)
                )
                self._check_notional(pair, qty_d * stop_est)
                self._lock_for_open_order(balances, order, stop_est)
                order.status = STATUS_OPEN

            state["counter"] = int(state["counter"]) + 1
            state["orders"].insert(0, order.to_dict())
            self._sync_balances(state, balances)
            return order

        return self.store.mutate(inner)

    def cancel_order(self, order_id: str) -> PaperOrder:
        """لغو سفارش باز و آزادسازی دقیق موجودی قفل‌شده."""

        def inner(state: dict[str, Any]) -> PaperOrder:
            self._ensure_seed(state)
            balances = self._balances(state)
            result: PaperOrder | None = None
            for idx, raw in enumerate(state["orders"]):
                order = PaperOrder.from_dict(raw)
                if order.id == order_id:
                    if not order.is_open:
                        raise PaperOrderRejected(
                            f"سفارش {order_id} باز نیست (وضعیت: {order.status})"
                        )
                    self._release_order_locks(balances, order)
                    order.status = STATUS_CANCELED
                    order.updated_at_ms = self._now()
                    order.note = "لغو دستی"
                    state["orders"][idx] = order.to_dict()
                    result = order
                    break
            if result is None:
                raise PaperOrderRejected(f"سفارش {order_id} یافت نشد")
            self._sync_balances(state, balances)
            return result

        return self.store.mutate(inner)

    def refresh(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """ارزیابی سفارش‌های باز (استاپ و لیمیت) با دادهٔ زندهٔ عمومی؛ فهرست رویدادها برمی‌گردد."""
        events: list[dict[str, Any]] = []

        def inner(state: dict[str, Any]) -> None:
            self._ensure_seed(state)
            balances = self._balances(state)
            for idx, raw in enumerate(list(state["orders"])):
                order = PaperOrder.from_dict(raw)
                if not order.is_open:
                    continue
                if symbol is not None and order.symbol != symbol:
                    continue
                if order.type in ("STOP_MARKET", "STOP_LIMIT") and not order.stop_triggered:
                    try:
                        last = self.provider.ticker(order.symbol).last_price
                    except Exception:
                        continue  # دادهٔ زنده در دسترس نیست؛ دفعهٔ بعد
                    if last is None or order.stop_price is None:
                        continue
                    triggered = (
                        last >= order.stop_price
                        if order.side == "buy"
                        else last <= order.stop_price
                    )
                    if not triggered:
                        continue
                    order.stop_triggered = True
                    events.append(
                        {"type": "triggered", "orderId": order.id, "price": format(last, "f")}
                    )
                    if order.type == "STOP_MARKET":
                        try:
                            book = self.provider.order_book(order.symbol, 100)
                            self._relock_to_free(balances, order)
                            fill = self._execute_market(balances, state, order, book)
                            order.fills = [fill]
                            order.status = STATUS_FILLED
                            order.avg_fill_price = fill.price
                            order.fee_paid = fill.fee
                            events.append(
                                {
                                    "type": "filled",
                                    "orderId": order.id,
                                    "qty": format(fill.qty, "f"),
                                }
                            )
                        except PaperOrderRejected as exc:
                            self._release_order_locks(balances, order)
                            order.status = STATUS_REJECTED
                            order.note = f"پس از تریگر اجرا نشد: {exc.message}"
                            events.append(
                                {"type": "rejected", "orderId": order.id, "reason": exc.message}
                            )
                    else:
                        order.note = "استاپ تریگر شد؛ به LIMIT باز تبدیل شد"
                elif order.type == "LIMIT" or (order.stop_triggered and order.type == "STOP_LIMIT"):
                    try:
                        book = self.provider.order_book(order.symbol, 100)
                    except Exception:
                        continue
                    before = sum(f.qty for f in order.fills)
                    self._try_fill_resting_limit(balances, state, order, book)
                    after = sum(f.qty for f in order.fills)
                    if after > before:
                        events.append(
                            {
                                "type": "filled",
                                "orderId": order.id,
                                "qty": format(after - before, "f"),
                            }
                        )
                state["orders"][idx] = order.to_dict()
            self._sync_balances(state, balances)

        self.store.mutate(inner)
        return events

    def account(self, refresh: bool = True, symbol: str | None = None) -> dict[str, Any]:
        """وضعیت حساب مجازی؛ به‌صورت پیش‌فرض اول سفارش‌های باز را با دفتر زنده ارزیابی می‌کند."""
        if refresh:
            self.refresh(symbol)
        state = self.store.load()
        self._ensure_seed(state)
        balances = PaperStore.balances_from_state(state)
        orders = PaperStore.orders_from_state(state)
        holdings: list[dict[str, Any]] = []
        for currency, bal in sorted(balances.items()):
            if currency in SEED_CURRENCIES or bal.total <= 0:
                continue
            price, quote_used = self._holding_price(currency)
            row: dict[str, Any] = {
                "currency": currency,
                "free": format(bal.free, "f"),
                "locked": format(bal.locked, "f"),
                "total": format(bal.total, "f"),
                "price": format(price, "f") if price is not None else None,
                "quote": quote_used,
            }
            if price is not None:
                row["value"] = format(bal.total * price, "f")
            basis = state.get("costBasis", {}).get(f"{currency}|{quote_used}")
            if basis is not None and price is not None and Decimal(basis["qty"]) > 0:
                unit_cost = Decimal(basis["basis"]) / Decimal(basis["qty"])
                row["avgCost"] = format(unit_cost, "f")
                row["unrealizedPnl"] = format((price - unit_cost) * bal.total, "f")
            holdings.append(row)
        return {
            "balances": {c: b.to_dict() for c, b in sorted(balances.items())},
            "holdings": holdings,
            "realizedPnl": dict(state.get("realizedPnl", {})),
            "openOrders": [o.to_dict() for o in orders if o.is_open],
            "orderHistory": [o.to_dict() for o in orders if not o.is_open][:50],
            "feeRatePct": float(self.fee_rate * 100),
            "paper": True,
            "disclaimer": "شبیه‌سازی محلی — هیچ سفارش واقعی ارسال نشده و هیچ کلید صرافی در کار نیست.",
        }

    def _holding_price(self, currency: str) -> tuple[Decimal | None, str]:
        """قیمت لحظه‌ای دارایی با اولویت جفت USDT و سپس IRT (فقط دادهٔ عمومی)."""
        for quote in ("USDT", "IRT"):
            try:
                ticker = self.provider.ticker(f"{currency}-{quote}")
            except Exception:
                continue
            if ticker.last_price is not None:
                return ticker.last_price, quote
        return None, "USDT"

    def orders(self, status: str | None = None) -> list[PaperOrder]:
        state = self.store.load()
        orders = PaperStore.orders_from_state(state)
        if status:
            orders = [o for o in orders if o.status == status.upper()]
        return orders

    def reset(self) -> dict[str, Any]:
        """بازنشانی کامل حساب شبیه‌سازی به موجودی اولیه."""

        def inner(state: dict[str, Any]) -> dict[str, Any]:
            state.clear()
            state["version"] = STATE_VERSION
            state["balances"] = {}
            state["orders"] = []
            state["counter"] = 0
            state["realizedPnl"] = {}
            state["costBasis"] = {}
            self._ensure_seed(state)
            return {"reset": True, "balances": state["balances"]}

        return self.store.mutate(inner)
