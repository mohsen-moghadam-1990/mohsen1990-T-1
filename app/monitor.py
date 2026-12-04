"""پایش خودکار استراتژی در پس‌زمینه — فقط اعلان؛ هیچ سفارشی نمی‌سازد.

حلقهٔ کارِ مراحل ۶ و ۷ را کامل می‌کند: کاربر KPIها را وارد کرده (مرحلهٔ ۷)،
دستیار پیشنهاد داده و ورود شبیه‌سازی ثبت شده — از اینجا به بعد این ماژول هر
موقعیتِ بازِ استراتژی را روی دادهٔ عمومی (تیکر اسپات، GET) می‌سنجد:
- رسیدن به **حد سود** (TP) → رویداد سطح info
- رسیدن به **حد ضرر** (SL) → رویداد سطح warn
- رویدادها به همان جریان هشدارهای مرحلهٔ ۶ (AlertStore) می‌روند تا کاربر یک
  جریان رویداد واحد داشته باشد.

الگوها از نمونهٔ واقعی gisoo-trader (بررسی‌شده، نه حدس):
- شفافیت پایش «چه چیزی زیر نظر است، آخرین مقدار چی بود، اگر اتفاقی نیفتاد چرا»
  (app/api/routers/watch.py): هر موقعیت lastCheckedAt/lastValue/lastError دارد؛
- کانال اعلان هرگز جریان اصلی را نمی‌شکند: خطای هر موقعیت فقط ثبت می‌شود؛
- هر موقعیت یک‌بارمصرف است: پس از TP/SL از فهرست پایش خارج می‌شود (وضعیت
  tp_hit/sl_hit) تا رویداد تکراری ساخته نشود.

مرز امنیتی: پایش فقط می‌خواند و اعلان می‌سازد — موجودی شبیه‌سازی را تغییر
نمی‌دهد و هیچ سفارشی (شبیه‌سازی یا واقعی) از این مسیر ساخته نمی‌شود؛ بستن
موقعیت تصمیم و عمل کاربر است.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

from .alerts import AlertEvent, AlertStore
from .common import OkexError
from .models import Ticker

# وضعیت‌های موقعیتِ تحت پایش
POS_WATCHING = "watching"
POS_TP_HIT = "tp_hit"
POS_SL_HIT = "sl_hit"
POS_CLOSED = "closed"

POS_STATUS_LABELS_FA: dict[str, str] = {
    POS_WATCHING: "در پایش",
    POS_TP_HIT: "🎯 رسید به حد سود",
    POS_SL_HIT: "🛡 رسید به حد ضرر",
    POS_CLOSED: "بسته‌شده توسط کاربر",
}

KIND_TP = "strategy_tp"
KIND_SL = "strategy_sl"


class _MarketSource(Protocol):
    """حداقل رابط منبع داده — فقط تیکر عمومی اسپات (GET)."""

    def ticker(self, symbol: str) -> Ticker: ...


@dataclass
class StrategyPosition:
    """یک موقعیتِ استراتژی تحت پایش — TP/SL از KPIهای کاربر در لحظهٔ ورود."""

    symbol: str
    side: str  # long | short
    entry_price: Decimal
    tp_price: Decimal
    sl_price: Decimal
    interval: str = "1h"
    paper_order_id: str | None = None
    status: str = POS_WATCHING
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: int = field(default_factory=lambda: int(time.time() * 1000))
    resolved_at: int | None = None
    last_checked_at: int | None = None
    last_value: str | None = None
    last_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "symbol": self.symbol,
            "side": self.side,
            "sideFa": "خرید (لانگ)" if self.side == "long" else "فروش (شورت)",
            "entryPrice": format(self.entry_price, "f"),
            "tpPrice": format(self.tp_price, "f"),
            "slPrice": format(self.sl_price, "f"),
            "interval": self.interval,
            "paperOrderId": self.paper_order_id,
            "status": self.status,
            "statusFa": POS_STATUS_LABELS_FA.get(self.status, self.status),
            "createdAt": self.created_at,
            "resolvedAt": self.resolved_at,
            "lastCheckedAt": self.last_checked_at,
            "lastValue": self.last_value,
            "lastError": self.last_error,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StrategyPosition:
        return cls(
            symbol=str(d["symbol"]),
            side=str(d["side"]),
            entry_price=Decimal(str(d["entryPrice"])),
            tp_price=Decimal(str(d["tpPrice"])),
            sl_price=Decimal(str(d["slPrice"])),
            interval=str(d.get("interval") or "1h"),
            paper_order_id=_opt_str(d.get("paperOrderId")),
            status=str(d.get("status") or POS_WATCHING),
            id=str(d["id"]),
            created_at=int(d.get("createdAt") or int(time.time() * 1000)),
            resolved_at=_opt_int(d.get("resolvedAt")),
            last_checked_at=_opt_int(d.get("lastCheckedAt")),
            last_value=_opt_str(d.get("lastValue")),
            last_error=_opt_str(d.get("lastError")),
        )


def _opt_int(raw: Any) -> int | None:
    return int(raw) if raw is not None else None


def _opt_str(raw: Any) -> str | None:
    return str(raw) if raw is not None else None


class StrategyPositionStore:
    """ذخیره‌گاه محلی موقعیت‌های تحت پایش — فایل gitignore-شده، اتمی، دسترسی ۰۶۰۰."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> list[StrategyPosition]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except (FileNotFoundError, OSError):
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        try:
            return [StrategyPosition.from_dict(p) for p in data.get("positions", [])]
        except (KeyError, ValueError, InvalidOperation):
            return []

    def _write(self, positions: list[StrategyPosition]) -> None:
        payload = {"positions": [p.to_dict() for p in positions]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def list_all(self) -> list[StrategyPosition]:
        with self._lock:
            return self._read()

    def add(self, position: StrategyPosition) -> StrategyPosition:
        with self._lock:
            positions = self._read()
            if any(p.id == position.id for p in positions):
                raise ValueError("شناسهٔ موقعیت تکراری است")
            positions.append(position)
            self._write(positions)
        return position

    def commit(self, positions: list[StrategyPosition]) -> None:
        """ذخیرهٔ اتمی کل فهرست پس از یک دور ارزیابی."""
        with self._lock:
            self._write(positions)

    def delete(self, position_id: str) -> bool:
        with self._lock:
            positions = self._read()
            kept = [p for p in positions if p.id != position_id]
            if len(kept) == len(positions):
                return False
            self._write(kept)
        return True


def evaluate_positions(
    provider: _MarketSource,
    positions: list[StrategyPosition],
    now_ms: int,
) -> list[AlertEvent]:
    """ارزیابی موقعیت‌های در حال پایش روی تیکر عمومی — خطا فقط ثبت می‌شود، هرگز پرتاب نمی‌شود."""
    events: list[AlertEvent] = []
    cache: dict[str, Ticker] = {}
    for pos in positions:
        if pos.status != POS_WATCHING:
            continue
        try:
            ticker = cache.get(pos.symbol)
            if ticker is None:
                ticker = provider.ticker(pos.symbol)
                cache[pos.symbol] = ticker
            last = ticker.last_price
            if last is None:
                raise ValueError("فیلد قیمت در تیکر در دسترس نیست")
        except (OkexError, ValueError, InvalidOperation, ArithmeticError) as exc:
            pos.last_checked_at = now_ms
            pos.last_error = str(exc)
            continue
        pos.last_checked_at = now_ms
        pos.last_value = format(last.normalize(), "f")
        pos.last_error = None
        hit_tp = last >= pos.tp_price if pos.side == "long" else last <= pos.tp_price
        hit_sl = last <= pos.sl_price if pos.side == "long" else last >= pos.sl_price
        if not (hit_tp or hit_sl):
            continue
        kind = KIND_TP if hit_tp else KIND_SL
        level = "info" if hit_tp else "warn"
        side_fa = "خرید (لانگ)" if pos.side == "long" else "فروش (شورت)"
        if hit_tp:
            title = f"🎯 به حد سود رسید: {pos.symbol} {side_fa}"
            body = (
                f"آخرین قیمت {pos.last_value} به هدف {format(pos.tp_price.normalize(), 'f')} رسید "
                f"(ورود {format(pos.entry_price.normalize(), 'f')})"
            )
        else:
            title = f"🛡 به حد ضرر رسید: {pos.symbol} {side_fa}"
            body = (
                f"آخرین قیمت {pos.last_value} به حد {format(pos.sl_price.normalize(), 'f')} رسید "
                f"(ورود {format(pos.entry_price.normalize(), 'f')}) — برای جلوگیری از زیان بیشتر تصمیم بگیرید"
            )
        events.append(
            AlertEvent(
                id=uuid.uuid4().hex[:12],
                rule_id=f"pos-{pos.id}",
                symbol=pos.symbol,
                kind=kind,
                level=level,
                title=title,
                body=body,
                value=pos.last_value or "",
                ts=now_ms,
            )
        )
        pos.status = POS_TP_HIT if hit_tp else POS_SL_HIT
        pos.resolved_at = now_ms
    return events


def run_strategy_monitor(
    provider: _MarketSource,
    pos_store: StrategyPositionStore,
    alert_store: AlertStore,
    now_ms: int | None = None,
) -> list[AlertEvent]:
    """یک دور پایش کامل: ارزیابی + ذخیرهٔ اتمی موقعیت‌ها و رویدادها — هیچ سفارشی نمی‌سازد."""
    ts = int(time.time() * 1000) if now_ms is None else now_ms
    positions = pos_store.list_all()
    events = evaluate_positions(provider, positions, ts)
    pos_store.commit(positions)
    if events:
        # رویدادهای استراتژی به همان جریان هشدارهای مرحلهٔ ۶ می‌روند (یک جریان واحد)
        alert_store.commit(alert_store.list_rules(), events)
    return events
