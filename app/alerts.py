"""هشدارهای بازار — پایش محلی و فقط‌خواندنی؛ هیچ هشداری سفارش نمی‌سازد.

الگوها از نمونهٔ واقعیِ بررسی‌شدهٔ همین ایده (gisoo-trader) گرفته شده‌اند، نه حدس:
- سطح‌بندی رویدادها info/warn/error و پنجرهٔ حذف تکرار ۵ دقیقه‌ای
  (app/notify/service.py در آن پروژه: LEVELS و DEDUPE_SECONDS=300) تا کاربر اسپم نشود؛
- شفافیت «چه چیزی پایش می‌شود، آخرین مقدار چی بود و اگر اتفاقی نیفتاد چرا»
  (app/api/routers/watch.py در همان پروژه) — هر قاعده lastChecked/lastValue/lastError دارد؛
- کانال اعلان هرگز نباید جریان اصلی را بشکند: خطای هر قاعده فقط ثبت می‌شود و
  هیچ‌وقت به کل پایش صدمه نمی‌زند.

انواع قاعده — همه بر فیلدهای واقعی و مستند تیکر اسپات صرافی (lastPrice،
priceChangePercent) یا تحلیل مرحلهٔ ۵ (لیکویید نظری روی کندل واقعی):
- price_above / price_below: عبور آخرین قیمت از آستانه؛
- change_pct_above / change_pct_below: تغییر ۲۴ساعتهٔ درصدی از آستانه عبور کند؛
- liq_distance_below: فاصلهٔ تا لیکویید نظریِ موقعیت لانگ/شورت با اهرم مشخص
  کمتر از حد شد → هشدار نزدیکی به لیکویید (سطح warn؛ اگر فاصله ≤ ۱٪ سطح error).

رفتار یک‌بارمحل (one-shot، پیش‌فرض روشن) مطابق رفتار رایجِ هشدار قیمت در
اپ‌های واقعی صرافی‌ها است: پس از یک هشدار، قاعده غیرفعال می‌شود.
همهٔ داده‌ها فقط در فایل محلی gitignore-شده (پیش‌فرض data/alerts.json با
دسترسی ۰۶۰۰ و نوشتن اتمی) ذخیره می‌شوند — همان قواعد امنیتی کلیدها.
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

from .client import INTERVALS
from .common import NetworkError, OkexError, normalize_symbol
from .derivatives import MAX_LEVERAGE, analyze_leverage_risk
from .models import Candle, Ticker

# انواع قاعده — فقط این‌ها مجازند
ALERT_KINDS = (
    "price_above",
    "price_below",
    "change_pct_above",
    "change_pct_below",
    "liq_distance_below",
)

ALERT_KIND_LABELS_FA: dict[str, str] = {
    "price_above": "قیمت بالای آستانه برود",
    "price_below": "قیمت زیر آستانه برود",
    "change_pct_above": "تغییر ۲۴ساعته بالای آستانه",
    "change_pct_below": "تغییر ۲۴ساعته زیر آستانه",
    "liq_distance_below": "فاصله تا لیکویید کمتر از حد",
}

LEVELS = ("info", "warn", "error")

# پنجرهٔ حذف تکرار — الگوی نمونهٔ واقعی (DEDUPE_SECONDS=300 در app/notify/service.py)
DEDUPE_SECONDS = 300.0

# سقف رویدادهای ذخیره‌شده (فایل محلی نباید بی‌نهایت بزرگ شود)
EVENTS_CAP = 200

# حد فاصلهٔ لیکویید برای تشدید سطح رویداد به error (نظری و تحلیلی، نه قانون صرافی)
LIQ_ERROR_LEVEL_PCT = Decimal("1")

# سقف منطقی آستانهٔ درصدی (تغییر ۲۴ساعته یا فاصلهٔ لیکویید)
MAX_PERCENT_THRESHOLD = Decimal("10000")

_PRICE_KINDS = ("price_above", "price_below")
_CHANGE_KINDS = ("change_pct_above", "change_pct_below")
_ABOVE_KINDS = ("price_above", "change_pct_above")


class _MarketSource(Protocol):
    """حداقل رابط منبع داده — فقط اندپوینت‌های عمومی اسپات (GET)."""

    def ticker(self, symbol: str) -> Ticker: ...
    def candles(self, symbol: str, interval: str, limit: int) -> list[Candle]: ...


@dataclass
class AlertRule:
    """یک قاعدهٔ هشدار — همهٔ مقادیر محلی‌اند و هیچ سفارشی نمی‌سازند."""

    symbol: str
    kind: str
    threshold: Decimal
    side: str = "long"  # فقط برای قاعدهٔ liq_distance_below
    leverage: int = 10  # فقط برای قاعدهٔ liq_distance_below
    interval: str = "1h"  # فقط برای قاعدهٔ liq_distance_below
    one_shot: bool = True
    enabled: bool = True
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: int = field(default_factory=lambda: int(time.time() * 1000))
    last_checked_at: int | None = None
    last_value: str | None = None
    last_triggered_at: int | None = None
    last_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "symbol": self.symbol,
            "kind": self.kind,
            "kindLabelFa": ALERT_KIND_LABELS_FA.get(self.kind, self.kind),
            "threshold": format(self.threshold, "f"),
            "side": self.side,
            "leverage": self.leverage,
            "interval": self.interval,
            "oneShot": self.one_shot,
            "enabled": self.enabled,
            "createdAt": self.created_at,
            "lastCheckedAt": self.last_checked_at,
            "lastValue": self.last_value,
            "lastTriggeredAt": self.last_triggered_at,
            "lastError": self.last_error,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AlertRule:
        return cls(
            symbol=str(d["symbol"]),
            kind=str(d["kind"]),
            threshold=Decimal(str(d["threshold"])),
            side=str(d.get("side") or "long"),
            leverage=int(d.get("leverage") or 10),
            interval=str(d.get("interval") or "1h"),
            one_shot=bool(d.get("oneShot", True)),
            enabled=bool(d.get("enabled", True)),
            id=str(d["id"]),
            created_at=int(d.get("createdAt") or int(time.time() * 1000)),
            last_checked_at=_opt_int(d.get("lastCheckedAt")),
            last_value=_opt_str(d.get("lastValue")),
            last_triggered_at=_opt_int(d.get("lastTriggeredAt")),
            last_error=_opt_str(d.get("lastError")),
        )


@dataclass(frozen=True)
class AlertEvent:
    """رویداد هشدار — فقط برای نمایش کاربر؛ هیچ اثر معاملاتی ندارد."""

    id: str
    rule_id: str
    symbol: str
    kind: str
    level: str
    title: str
    body: str
    value: str
    ts: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ruleId": self.rule_id,
            "symbol": self.symbol,
            "kind": self.kind,
            "level": self.level,
            "title": self.title,
            "body": self.body,
            "value": self.value,
            "ts": self.ts,
        }


def _opt_int(raw: Any) -> int | None:
    return int(raw) if raw is not None else None


def _opt_str(raw: Any) -> str | None:
    return str(raw) if raw is not None else None


def new_alert_rule(
    symbol: str,
    kind: str,
    threshold: str,
    side: str = "long",
    leverage: int = 10,
    interval: str = "1h",
    one_shot: bool = True,
) -> AlertRule:
    """ساخت قاعده با اعتبارسنجی کامل — ورودی نامعتبر ValueError می‌دهد."""
    sym = normalize_symbol(symbol)
    if kind not in ALERT_KINDS:
        raise ValueError(f"نوع هشدار نامعتبر: «{kind}»؛ انواع مجاز: {', '.join(ALERT_KINDS)}")
    try:
        th = Decimal(str(threshold).strip())
    except InvalidOperation as exc:
        raise ValueError(f"آستانهٔ نامعتبر: «{threshold}»") from exc
    if th <= 0:
        raise ValueError("آستانه باید مثبت باشد")
    if kind in _CHANGE_KINDS and abs(th) > MAX_PERCENT_THRESHOLD:
        raise ValueError("آستانهٔ درصدی خارج از محدودهٔ منطقی است")
    if kind in ("liq_distance_below",):
        if side not in ("long", "short"):
            raise ValueError("جهت موقعیت فقط long یا short است")
        if not 1 <= leverage <= MAX_LEVERAGE:
            raise ValueError(f"اهرم باید بین ۱ تا {MAX_LEVERAGE} باشد")
        if interval not in INTERVALS:
            raise ValueError(f"بازهٔ نامعتبر «{interval}»؛ بازه‌های مجاز: {', '.join(INTERVALS)}")
    return AlertRule(
        symbol=sym,
        kind=kind,
        threshold=th,
        side=side,
        leverage=leverage,
        interval=interval,
        one_shot=one_shot,
    )


class AlertStore:
    """ذخیره‌گاه محلی قواعد و رویدادها — فایل gitignore-شده، نوشتن اتمی، دسترسی ۰۶۰۰."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> tuple[list[AlertRule], list[AlertEvent]]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return [], []
        except OSError:
            return [], []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return [], []
        rules = [AlertRule.from_dict(r) for r in data.get("rules", [])]
        events = [
            AlertEvent(
                id=str(e["id"]),
                rule_id=str(e["ruleId"]),
                symbol=str(e["symbol"]),
                kind=str(e["kind"]),
                level=str(e.get("level") or "info"),
                title=str(e.get("title") or ""),
                body=str(e.get("body") or ""),
                value=str(e.get("value") or ""),
                ts=int(e.get("ts") or 0),
            )
            for e in data.get("events", [])
        ]
        return rules, events

    def _write(self, rules: list[AlertRule], events: list[AlertEvent]) -> None:
        payload = {
            "rules": [r.to_dict() for r in rules],
            "events": [e.to_dict() for e in events[-EVENTS_CAP:]],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def list_rules(self) -> list[AlertRule]:
        with self._lock:
            rules, _ = self._read()
        return rules

    def list_events(self) -> list[AlertEvent]:
        with self._lock:
            _, events = self._read()
        return events

    def add_rule(self, rule: AlertRule) -> AlertRule:
        with self._lock:
            rules, events = self._read()
            if any(r.id == rule.id for r in rules):
                raise ValueError("شناسهٔ قاعده تکراری است")
            rules.append(rule)
            self._write(rules, events)
        return rule

    def update_rule(self, rule: AlertRule) -> AlertRule:
        with self._lock:
            rules, events = self._read()
            for i, existing in enumerate(rules):
                if existing.id == rule.id:
                    rules[i] = rule
                    self._write(rules, events)
                    return rule
        raise ValueError(f"قاعدهٔ {rule.id} یافت نشد")

    def delete_rule(self, rule_id: str) -> bool:
        with self._lock:
            rules, events = self._read()
            kept = [r for r in rules if r.id != rule_id]
            if len(kept) == len(rules):
                return False
            self._write(kept, events)
        return True

    def commit(self, rules: list[AlertRule], new_events: list[AlertEvent]) -> None:
        """ذخیرهٔ اتمی قواعد به‌روزشده + افزودن رویدادهای تازه (با سقف EVENTS_CAP)."""
        with self._lock:
            _, events = self._read()
            self._write(rules, events + new_events)


def _measure(
    provider: _MarketSource, rule: AlertRule, cache: dict[str, Ticker]
) -> tuple[Decimal, bool]:
    """مقدار فعلی قاعده + اینکه شرط فعال شده یا نه — فقط GET عمومی."""
    if rule.kind in _PRICE_KINDS or rule.kind in _CHANGE_KINDS:
        t = cache.get(rule.symbol)
        if t is None:
            t = provider.ticker(rule.symbol)
            cache[rule.symbol] = t
        if rule.kind in _PRICE_KINDS:
            value = t.last_price
        else:
            value = t.price_change_percent
        if value is None:
            raise ValueError("فیلد قیمت در تیکر در دسترس نیست")
        fire = value >= rule.threshold if rule.kind in _ABOVE_KINDS else value <= rule.threshold
        return value, fire
    # liq_distance_below — بازاستفاده از تحلیل مرحلهٔ ۵ (کندل واقعی، فقط GET عمومی)
    analysis = analyze_leverage_risk(
        provider, rule.symbol, rule.side, rule.leverage, None, rule.interval
    )
    value = Decimal(str(analysis["liquidationDistancePct"]))
    return value, value <= rule.threshold


def _event_level(kind: str, value: Decimal) -> str:
    if kind == "liq_distance_below":
        return "error" if value <= LIQ_ERROR_LEVEL_PCT else "warn"
    return "info"


def _event_text(rule: AlertRule, value: Decimal) -> tuple[str, str]:
    sym = rule.symbol
    val = format(value.normalize(), "f")
    th = format(rule.threshold.normalize(), "f")
    if rule.kind == "price_above":
        return f"{sym} به بالای آستانه رسید", f"آخرین قیمت {val} ≥ آستانهٔ {th}"
    if rule.kind == "price_below":
        return f"{sym} به زیر آستانه رفت", f"آخرین قیمت {val} ≤ آستانهٔ {th}"
    if rule.kind == "change_pct_above":
        return f"{sym}: تغییر ۲۴ساعته بالای آستانه", f"تغییر ۲۴ساعته {val}٪ ≥ آستانهٔ {th}٪"
    if rule.kind == "change_pct_below":
        return f"{sym}: تغییر ۲۴ساعته زیر آستانه", f"تغییر ۲۴ساعته {val}٪ ≤ آستانهٔ {th}٪"
    side_fa = "لانگ" if rule.side == "long" else "شورت"
    return (
        f"نزدیکی به لیکویید: {sym} {side_fa} {rule.leverage}x",
        f"فاصلهٔ تا لیکویید نظری {val}٪ (آستانهٔ {th}٪) — لیکویید واقعی به دلیل MMR و کارمزد زودتر رخ می‌دهد",
    )


def evaluate_rules(
    provider: _MarketSource,
    rules: list[AlertRule],
    now_ms: int,
    dedupe_seconds: float = DEDUPE_SECONDS,
) -> tuple[list[AlertEvent], list[AlertRule]]:
    """ارزیابی همهٔ قاعده‌های فعال — خطای هر قاعده فقط ثبت می‌شود (کانال اعلان هرگز نمی‌شکند)."""
    events: list[AlertEvent] = []
    cache: dict[str, Ticker] = {}
    for rule in rules:
        if not rule.enabled:
            continue
        try:
            value, fire = _measure(provider, rule, cache)
        except (OkexError, NetworkError, ValueError, InvalidOperation, ArithmeticError) as exc:
            rule.last_checked_at = now_ms
            rule.last_error = str(exc)
            continue
        rule.last_checked_at = now_ms
        rule.last_value = format(value.normalize(), "f")
        rule.last_error = None
        if not fire:
            continue
        if (
            rule.last_triggered_at is not None
            and now_ms - rule.last_triggered_at < dedupe_seconds * 1000
        ):
            continue  # داخل پنجرهٔ حذف تکرار — رویداد تازه ساخته نمی‌شود
        title, body = _event_text(rule, value)
        events.append(
            AlertEvent(
                id=uuid.uuid4().hex[:12],
                rule_id=rule.id,
                symbol=rule.symbol,
                kind=rule.kind,
                level=_event_level(rule.kind, value),
                title=title,
                body=body,
                value=rule.last_value,
                ts=now_ms,
            )
        )
        rule.last_triggered_at = now_ms
        if rule.one_shot:
            rule.enabled = False
    return events, rules


def run_alert_check(
    provider: _MarketSource, store: AlertStore, now_ms: int | None = None
) -> list[AlertEvent]:
    """یک دور پایش کامل: ارزیابی قواعد + ذخیرهٔ اتمی نتیجه — هیچ سفارشی ساخته نمی‌شود."""
    ts = int(time.time() * 1000) if now_ms is None else now_ms
    events, updated = evaluate_rules(provider, store.list_rules(), ts)
    store.commit(updated, events)
    return events
