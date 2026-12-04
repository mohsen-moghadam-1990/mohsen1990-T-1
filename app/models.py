"""مدل‌های دادهٔ بازار.

همهٔ قیمت‌ها و مقادیر در API اوکی‌اکسچنج به‌صورت «رشته» می‌آیند؛ اینجا به Decimal
تبدیل می‌شوند تا در مراحل بعد (تحلیل و معامله) خطای ممیز شناور نداشته باشیم.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any


def dec(value: Any) -> Decimal | None:
    """تبدیل امن رشته/عدد به Decimal؛ ورودی نامعتبر → None."""
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _int(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes")


def _s(value: Decimal | None) -> str | None:
    """Decimal → رشتهٔ بدون نماد علمی (برای JSON)."""
    return None if value is None else format(value, "f")


@dataclass(frozen=True)
class Pair:
    symbol: str
    base: str
    quote: str
    price_tick: Decimal | None = None
    quantity_tick: Decimal | None = None
    min_notional: Decimal | None = None
    max_notional: Decimal | None = None
    order_types: tuple[str, ...] = ()
    is_trade: bool | None = None
    is_cancel_order: bool | None = None

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Pair:
        types = str(d.get("orderTypes") or "")
        return cls(
            symbol=str(d.get("symbol") or ""),
            base=str(d.get("base") or ""),
            quote=str(d.get("quote") or ""),
            price_tick=dec(d.get("priceTick")),
            quantity_tick=dec(d.get("quantityTick")),
            min_notional=dec(d.get("minNotional")),
            max_notional=dec(d.get("maxNotional")),
            order_types=tuple(t for t in types.split(",") if t),
            is_trade=_bool(d.get("isTrade")),
            is_cancel_order=_bool(d.get("isCancelOrder")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "base": self.base,
            "quote": self.quote,
            "priceTick": _s(self.price_tick),
            "quantityTick": _s(self.quantity_tick),
            "minNotional": _s(self.min_notional),
            "maxNotional": _s(self.max_notional),
            "orderTypes": list(self.order_types),
            "isTrade": self.is_trade,
            "isCancelOrder": self.is_cancel_order,
        }


@dataclass(frozen=True)
class Ticker:
    symbol: str
    last_price: Decimal | None = None
    open_price: Decimal | None = None
    high_price: Decimal | None = None
    low_price: Decimal | None = None
    volume: Decimal | None = None
    quote_volume: Decimal | None = None
    price_change: Decimal | None = None
    price_change_percent: Decimal | None = None
    weighted_avg_price: Decimal | None = None
    update_time: int | None = None

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Ticker:
        return cls(
            symbol=str(d.get("symbol") or ""),
            last_price=dec(d.get("lastPrice")),
            open_price=dec(d.get("openPrice")),
            high_price=dec(d.get("highPrice")),
            low_price=dec(d.get("lowPrice")),
            volume=dec(d.get("volume")),
            quote_volume=dec(d.get("quoteVolume")),
            price_change=dec(d.get("priceChange")),
            price_change_percent=dec(d.get("priceChangePercent")),
            weighted_avg_price=dec(d.get("weightedAvgPrice")),
            update_time=_int(d.get("updateTime")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "lastPrice": _s(self.last_price),
            "openPrice": _s(self.open_price),
            "highPrice": _s(self.high_price),
            "lowPrice": _s(self.low_price),
            "volume": _s(self.volume),
            "quoteVolume": _s(self.quote_volume),
            "priceChange": _s(self.price_change),
            "priceChangePercent": _s(self.price_change_percent),
            "weightedAvgPrice": _s(self.weighted_avg_price),
            "updateTime": self.update_time,
        }


@dataclass(frozen=True)
class OrderBook:
    """دفتر سفارش؛ bids از بالاترین قیمت به پایین، asks از پایین‌ترین به بالا."""

    symbol: str | None = None
    bids: tuple[tuple[Decimal, Decimal], ...] = ()
    asks: tuple[tuple[Decimal, Decimal], ...] = ()
    update_id: int | None = None

    @classmethod
    def from_api(cls, d: dict[str, Any], symbol: str | None = None) -> OrderBook:
        def levels(rows: Any) -> tuple[tuple[Decimal, Decimal], ...]:
            out: list[tuple[Decimal, Decimal]] = []
            for r in rows or []:
                try:
                    p_raw, q_raw = r[0], r[1]
                except (IndexError, TypeError):
                    continue
                p, q = dec(p_raw), dec(q_raw)
                if p is not None and q is not None:
                    out.append((p, q))
            return tuple(out)

        return cls(
            symbol=symbol,
            bids=levels(d.get("bids")),
            asks=levels(d.get("asks")),
            update_id=_int(d.get("id")),
        )

    @property
    def best_bid(self) -> Decimal | None:
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> Decimal | None:
        return self.asks[0][0] if self.asks else None

    @property
    def spread(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return self.best_ask - self.best_bid

    @property
    def mid(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / 2

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "updateId": self.update_id,
            "bids": [{"p": _s(p), "q": _s(q)} for p, q in self.bids],
            "asks": [{"p": _s(p), "q": _s(q)} for p, q in self.asks],
        }


@dataclass(frozen=True)
class Trade:
    id: str | None = None
    price: Decimal | None = None
    qty: Decimal | None = None
    quote_qty: Decimal | None = None
    time: int | None = None
    is_buyer_maker: bool | None = None

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Trade:
        trade_id = d.get("id")
        return cls(
            id=None if trade_id is None else str(trade_id),
            price=dec(d.get("price")),
            qty=dec(d.get("qty")),
            quote_qty=dec(d.get("quoteQty")),
            time=_int(d.get("time")),
            is_buyer_maker=_bool(d.get("isBuyerMaker")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "price": _s(self.price),
            "qty": _s(self.qty),
            "quoteQty": _s(self.quote_qty),
            "time": self.time,
            "isBuyerMaker": self.is_buyer_maker,
        }


@dataclass(frozen=True)
class Candle:
    """میلهٔ کندل؛ open_time بر حسب میلی‌ثانیه UTC."""

    open_time: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal | None = None

    @classmethod
    def from_api(cls, d: Any) -> Candle | None:
        if not isinstance(d, dict):
            return None
        open_time = _int(d.get("time") or d.get("openTime") or d.get("open_time"))
        o, h, low, c = (
            dec(d.get("open")),
            dec(d.get("high")),
            dec(d.get("low")),
            dec(d.get("close")),
        )
        if open_time is None or c is None or o is None:
            return None
        return cls(
            open_time=open_time,
            open=o,
            high=h if h is not None else c,
            low=low if low is not None else c,
            close=c,
            volume=dec(d.get("volume")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "t": self.open_time,
            "o": _s(self.open),
            "h": _s(self.high),
            "l": _s(self.low),
            "c": _s(self.close),
            "v": _s(self.volume),
        }
