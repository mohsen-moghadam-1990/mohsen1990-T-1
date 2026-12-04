"""خط لولهٔ تحلیل عمیق: snapshot بازار → عامل‌های تخصصی → گزارش نهایی.

- هر عامل در نخ جداگانه اجرا می‌شود؛ شکست یک عامل بقیه را از کار نمی‌اندازد.
- اگر عامل جمع‌بندی در دسترس نباشد، گزارش قاعده‌محور جایگزین (بدون LLM) ساخته می‌شود.
- هیچ کلید یا اطلاعات حساسی در ورودی/خروجی این خط لوله نیست.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from ..llm.client import LLMClient, LLMError
from .prompts import AGENTS, SYNTH_SYSTEM, AgentSpec, agent_user_prompt, synthesis_user_prompt
from .snapshot import DEFAULT_CANDLES_LIMIT, MarketSnapshot, build_snapshot

DISCLAIMER = (
    "این گزارش صرفاً خلاصهٔ تحلیلی/آموزشی از دادهٔ عمومی بازار است و توصیهٔ معاملاتی نیست؛ "
    "مسئولیت هر تصمیم با خود کاربر است."
)

DIRECTIONS = ("bullish", "bearish", "neutral")
STRENGTHS = ("strong", "moderate", "weak")
MAX_LEVELS = 6


@dataclass(frozen=True)
class Signal:
    """یک سیگنال یافت‌شده توسط عامل."""

    direction: str
    text: str
    strength: str

    def to_dict(self) -> dict[str, str]:
        return {"direction": self.direction, "text": self.text, "strength": self.strength}


@dataclass
class AgentFinding:
    """نتیجهٔ اجرای یک عامل (موفق یا ناموفق)."""

    key: str
    title: str
    status: str = "ok"  # ok | failed
    summary: str = ""
    signals: list[Signal] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    confidence: int | None = None
    key_levels: dict[str, list[float]] | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "status": self.status,
            "summary": self.summary,
            "signals": [s.to_dict() for s in self.signals],
            "risks": list(self.risks),
            "confidence": self.confidence,
            "keyLevels": self.key_levels,
            "error": self.error,
        }


@dataclass
class DeepReport:
    """خروجی کامل خط لولهٔ تحلیل عمیق."""

    symbol: str
    interval: str
    generated_at_ms: int
    model: str
    llm_base_url: str
    demo: bool
    snapshot: MarketSnapshot
    findings: list[AgentFinding]
    report_md: str
    report_status: str = "ok"  # ok | fallback
    disclaimer: str = DISCLAIMER

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "interval": self.interval,
            "generatedAtMs": self.generated_at_ms,
            "model": self.model,
            "llmBaseUrl": self.llm_base_url,
            "demo": self.demo,
            "reportMd": self.report_md,
            "reportStatus": self.report_status,
            "disclaimer": self.disclaimer,
            "findings": [f.to_dict() for f in self.findings],
            "snapshot": self.snapshot.to_dict(max_candles=60),
        }


def _norm_direction(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text.startswith("bull") or "صعودی" in text:
        return "bullish"
    if text.startswith("bear") or "نزولی" in text:
        return "bearish"
    return "neutral"


def _norm_strength(value: Any) -> str:
    text = str(value or "").strip().lower()
    if "strong" in text or "قوی" in text:
        return "strong"
    if "weak" in text or "ضعیف" in text:
        return "weak"
    return "moderate"


def _as_float(value: Any) -> float | None:
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _parse_levels(raw: Any) -> dict[str, list[float]] | None:
    if not isinstance(raw, dict):
        return None

    def side(key: str) -> list[float]:
        values = raw.get(key)
        if not isinstance(values, list):
            return []
        out = [f for f in (_as_float(v) for v in values[:MAX_LEVELS]) if f is not None]
        return sorted(out)

    levels = {"supports": side("supports"), "resistances": side("resistances")}
    if not levels["supports"] and not levels["resistances"]:
        return None
    return levels


def parse_finding(spec: AgentSpec, payload: dict[str, Any]) -> AgentFinding:
    """تبدیل پاسخ JSON عامل به مدل تایپ‌شده با تحمل خطا (بدون crash)."""
    signals_raw = payload.get("signals")
    signals: list[Signal] = []
    if isinstance(signals_raw, list):
        for item in signals_raw[:6]:
            if isinstance(item, dict) and str(item.get("text") or "").strip():
                signals.append(
                    Signal(
                        direction=_norm_direction(item.get("direction")),
                        text=str(item["text"]).strip(),
                        strength=_norm_strength(item.get("strength")),
                    )
                )
    risks_raw = payload.get("risks")
    risks = (
        [str(r).strip() for r in risks_raw if str(r).strip()] if isinstance(risks_raw, list) else []
    )
    confidence_raw = payload.get("confidence")
    try:
        confidence = (
            max(0, min(100, int(float(confidence_raw)))) if confidence_raw is not None else None
        )
    except (TypeError, ValueError):
        confidence = None
    summary = str(payload.get("summary") or "").strip()
    return AgentFinding(
        key=spec.key,
        title=spec.title,
        status="ok",
        summary=summary,
        signals=signals,
        risks=risks[:6],
        confidence=confidence,
        key_levels=_parse_levels(payload.get("key_levels")),
    )


def _run_one(llm: LLMClient, spec: AgentSpec, snapshot: MarketSnapshot) -> AgentFinding:
    try:
        from ..llm.client import extract_json

        answer = llm.complete(system=spec.system, user=agent_user_prompt(spec, snapshot))
        return parse_finding(spec, extract_json(answer))
    except LLMError as exc:
        return AgentFinding(key=spec.key, title=spec.title, status="failed", error=str(exc))
    except Exception as exc:  # عامل نباید کل خط لوله را بیندازد
        return AgentFinding(
            key=spec.key, title=spec.title, status="failed", error=f"خطای غیرمنتظره: {exc}"
        )


def run_agents(llm: LLMClient, snapshot: MarketSnapshot, workers: int = 3) -> list[AgentFinding]:
    """اجرای موازی عامل‌ها (ترتیب خروجی همان ترتیب تعریف عامل‌هاست)."""
    findings: list[AgentFinding | None] = [None] * len(AGENTS)
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(AGENTS)))) as pool:
        futures: dict[Future[AgentFinding], int] = {}
        for index, spec in enumerate(AGENTS):
            futures[pool.submit(_run_one, llm, spec, snapshot)] = index
        for future, index in futures.items():
            findings[index] = future.result()
    return [
        f if f is not None else AgentFinding(key="unknown", title="؟", status="failed")
        for f in findings
    ]


def _findings_compact(findings: list[AgentFinding]) -> str:
    rows = []
    for f in findings:
        row = {
            "agent": f.title,
            "status": f.status,
            "summary": f.summary or (f.error or ""),
            "signals": [s.to_dict() for s in f.signals],
            "risks": f.risks,
            "confidence": f.confidence,
            "keyLevels": f.key_levels,
        }
        rows.append(row)
    return json.dumps(rows, ensure_ascii=False)


def fallback_report(snapshot: MarketSnapshot, findings: list[AgentFinding]) -> str:
    """گزارش قاعده‌محور جایگزین وقتی عامل جمع‌بندی در دسترس نیست (بدون LLM)."""
    ticker = snapshot.ticker
    ind = snapshot.indicators

    def num(value: Any) -> str:
        return "—" if value is None else f"{value}"

    lines = [
        f"# گزارش تحلیل عمیق {snapshot.symbol} ({snapshot.interval})",
        "",
        "> حالت جایگزین: عامل جمع‌بندی (LLM) در دسترس نبود؛ این بخش به‌صورت قاعده‌محور از دادهٔ بازار ساخته شده است.",
        "",
        "## خلاصهٔ اجرایی",
        f"- آخرین قیمت: {num(ticker.get('lastPrice'))} | تغییر ۲۴ساعت: {num(ticker.get('priceChangePercent'))}٪",
        f"- سقف/کف ۲۴ساعت: {num(ticker.get('highPrice'))} / {num(ticker.get('lowPrice'))}",
        "",
        "## یافته‌های عامل‌ها",
    ]
    for f in findings:
        lines.append(
            f"### {f.title} — {'✅' if f.status == 'ok' else '❌ ' + (f.error or 'ناموفق')}"
        )
        if f.summary:
            lines.append(f"- {f.summary}")
        for s in f.signals:
            arrow = {"bullish": "▲", "bearish": "▼", "neutral": "■"}.get(s.direction, "■")
            lines.append(f"- {arrow} [{s.strength}] {s.text}")
        for r in f.risks:
            lines.append(f"- ⚠️ {r}")
        if f.confidence is not None:
            lines.append(f"- اطمینان عامل: {f.confidence}٪")
        lines.append("")
    lines += [
        "## سطوح و سنجه‌های کلیدی (از دادهٔ بازار)",
        f"- SMA20: {num(ind.get('sma20'))} | SMA50: {num(ind.get('sma50'))} | RSI14: {num(ind.get('rsi14'))}",
        f"- ATR14: {num(ind.get('atr14'))} | نوسان محقق‌شدهٔ اخیر: {num(ind.get('realizedVolPct20'))}٪",
        f"- اسپرد: {num(snapshot.book.get('spreadPct'))}٪ | فشار خرید دفتر: {num(snapshot.book.get('bidAskImbalancePct'))}٪",
        f"- فشار تهاجمی خرید (معاملات اخیر): {num(snapshot.trades.get('buyPressurePct'))}٪",
        "",
        "## هشدارها",
        "- این گزارش توصیهٔ معاملاتی نیست.",
        "",
    ]
    return "\n".join(lines)


def synthesize(llm: LLMClient, snapshot: MarketSnapshot, findings: list[AgentFinding]) -> str:
    """گزارش نهایی Markdown از عامل جمع‌بندی؛ در خطا LLMError پرتاب می‌شود (فراخوان fallback می‌کند)."""
    return llm.complete(
        system=SYNTH_SYSTEM,
        user=synthesis_user_prompt(snapshot, _findings_compact(findings)),
    )


def run_deep_analysis(
    provider: Any,
    llm: LLMClient,
    symbol: str,
    interval: str = "1h",
    candles_limit: int = DEFAULT_CANDLES_LIMIT,
) -> DeepReport:
    """اجرای کامل خط لوله؛ همیشه DeepReport برمی‌گرداند (شکست عامل‌ها داخل نتیجه ثبت می‌شود)."""
    snapshot = build_snapshot(
        provider,
        symbol,
        interval=interval,
        candles_limit=candles_limit,
    )
    findings = run_agents(llm, snapshot)
    try:
        report_md = synthesize(llm, snapshot, findings)
        report_status = "ok"
        if not report_md.strip():
            raise LLMError("گزارش نهایی خالی بود")
    except LLMError:
        report_md = fallback_report(snapshot, findings)
        report_status = "fallback"
    demo = bool(getattr(provider, "demo", False)) or llm.model.startswith("mock")
    return DeepReport(
        symbol=snapshot.symbol,
        interval=interval,
        generated_at_ms=int(time.time() * 1000),
        model=llm.model,
        llm_base_url=llm.base_url,
        demo=demo,
        snapshot=snapshot,
        findings=findings,
        report_md=report_md,
        report_status=report_status,
    )
