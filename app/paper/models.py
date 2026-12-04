"""مدل‌های شبیه‌سازی معامله (سفارش کاغذی، پر شدن، حساب مجازی)."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

SIDES = ("buy", "sell")
TYPES = ("LIMIT", "MARKET", "STOP_LIMIT", "STOP_MARKET")

STATUS_OPEN = "OPEN"
STATUS_FILLED = "FILLED"
STATUS_CANCELED = "CANCELED"
STATUS_REJECTED = "REJECTED"

STATE_VERSION = 1


@dataclass
class PaperFill:
    """یک پر شدن واقعی‌نما (قیمت از دفتر سفارش زنده)."""

    order_id: str
    symbol: str
    side: str
    price: Decimal
    qty: Decimal
    notional: Decimal
    fee: Decimal
    time_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "orderId": self.order_id,
            "symbol": self.symbol,
            "side": self.side,
            "price": format(self.price, "f"),
            "qty": format(self.qty, "f"),
            "notional": format(self.notional, "f"),
            "fee": format(self.fee, "f"),
            "timeMs": self.time_ms,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PaperFill:
        return cls(
            order_id=str(d["orderId"]),
            symbol=str(d["symbol"]),
            side=str(d["side"]),
            price=Decimal(str(d["price"])),
            qty=Decimal(str(d["qty"])),
            notional=Decimal(str(d["notional"])),
            fee=Decimal(str(d["fee"])),
            time_ms=int(d["timeMs"]),
        )


@dataclass
class PaperOrder:
    """سفارش کاغذی — چرخهٔ وضعیت: OPEN → FILLED | CANCELED | REJECTED.

    locked_quote / locked_base: مقدار دقیق موجودی قفل‌شده برای این سفارش،
    تا در لغو یا پر شدن کامل بدون باقی‌مانده آزاد شود.
    """

    id: str
    symbol: str
    side: str  # buy | sell
    type: str  # LIMIT | MARKET | STOP_LIMIT | STOP_MARKET
    qty: Decimal
    price: Decimal | None = None  # برای LIMIT و STOP_LIMIT
    stop_price: Decimal | None = None  # برای STOP_LIMIT و STOP_MARKET
    status: str = STATUS_OPEN
    quote: str = "USDT"
    base: str = ""
    locked_quote: Decimal = field(default_factory=lambda: Decimal("0"))
    locked_base: Decimal = field(default_factory=lambda: Decimal("0"))
    stop_triggered: bool = False
    avg_fill_price: Decimal | None = None
    fee_paid: Decimal | None = None
    created_at_ms: int = 0
    updated_at_ms: int = 0
    note: str = ""
    fills: list[PaperFill] = field(default_factory=list)

    @property
    def is_open(self) -> bool:
        return self.status == STATUS_OPEN

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "symbol": self.symbol,
            "side": self.side,
            "type": self.type,
            "qty": format(self.qty, "f"),
            "price": format(self.price, "f") if self.price is not None else None,
            "stopPrice": format(self.stop_price, "f") if self.stop_price is not None else None,
            "status": self.status,
            "quote": self.quote,
            "base": self.base,
            "lockedQuote": format(self.locked_quote, "f"),
            "lockedBase": format(self.locked_base, "f"),
            "stopTriggered": self.stop_triggered,
            "avgFillPrice": format(self.avg_fill_price, "f")
            if self.avg_fill_price is not None
            else None,
            "feePaid": format(self.fee_paid, "f") if self.fee_paid is not None else None,
            "createdAtMs": self.created_at_ms,
            "updatedAtMs": self.updated_at_ms,
            "note": self.note,
            "fills": [f.to_dict() for f in self.fills],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PaperOrder:
        fills = [PaperFill.from_dict(f) for f in d.get("fills", [])]
        return cls(
            id=str(d["id"]),
            symbol=str(d["symbol"]),
            side=str(d["side"]),
            type=str(d["type"]),
            qty=Decimal(str(d["qty"])),
            price=Decimal(str(d["price"])) if d.get("price") is not None else None,
            stop_price=Decimal(str(d["stopPrice"])) if d.get("stopPrice") is not None else None,
            status=str(d["status"]),
            quote=str(d.get("quote") or "USDT"),
            base=str(d.get("base") or ""),
            locked_quote=Decimal(str(d.get("lockedQuote") or "0")),
            locked_base=Decimal(str(d.get("lockedBase") or "0")),
            stop_triggered=bool(d.get("stopTriggered", False)),
            avg_fill_price=Decimal(str(d["avgFillPrice"]))
            if d.get("avgFillPrice") is not None
            else None,
            fee_paid=Decimal(str(d["feePaid"])) if d.get("feePaid") is not None else None,
            created_at_ms=int(d.get("createdAtMs") or 0),
            updated_at_ms=int(d.get("updatedAtMs") or 0),
            note=str(d.get("note") or ""),
            fills=fills,
        )


@dataclass
class Balance:
    """موجودی مجازی یک ارز: آزاد + قفل‌شده (برای سفارش‌های باز)."""

    free: Decimal = Decimal("0")
    locked: Decimal = Decimal("0")

    @property
    def total(self) -> Decimal:
        return self.free + self.locked

    def to_dict(self) -> dict[str, str]:
        return {"free": format(self.free, "f"), "locked": format(self.locked, "f")}


class PaperOrderRejected(Exception):
    """سفارش شبیه‌سازی به دلیل نقض شرایط واقعی صرافی رد شد."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message
