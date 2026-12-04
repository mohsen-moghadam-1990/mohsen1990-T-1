import json

from app.agents.pipeline import (
    AgentFinding,
    fallback_report,
    parse_finding,
    run_agents,
    run_deep_analysis,
)
from app.agents.prompts import AGENTS, TECHNICAL_AGENT, agent_user_prompt
from app.agents.snapshot import MarketSnapshot, build_snapshot
from app.demo import DemoProvider
from app.llm.client import MockLLMClient

NOW = 1_733_374_800_000
SYMBOL = "BTC-USDT"


def make_provider() -> DemoProvider:
    return DemoProvider(now_ms=NOW)


def make_snapshot() -> MarketSnapshot:
    return build_snapshot(make_provider(), SYMBOL, interval="1h", candles_limit=100)


def test_snapshot_fields_and_no_secrets():
    snap = make_snapshot()
    assert snap.symbol == SYMBOL and snap.interval == "1h"
    assert snap.indicators["candleCount"] == 100
    assert snap.indicators["sma20"] is not None
    assert snap.indicators["rsi14"] is not None
    assert snap.indicators["atr14"] is not None
    assert snap.book["bestBid"] is not None and snap.book["bestAsk"] is not None
    assert snap.trades["sampleCount"] > 0
    raw = snap.to_prompt_json()
    for secret_marker in ("api_key", "apikey", "secret", "token", "x-signature", "authorization"):
        assert secret_marker.lower() not in raw.lower()
    data = json.loads(raw)
    assert len(data["candlesOldToNew"]) <= 120
    assert data["candlesOldToNew"][0]["t"] <= data["candlesOldToNew"][-1]["t"]


def test_snapshot_prompt_candles_cap():
    snap = make_snapshot()
    compact = json.loads(snap.to_prompt_json(max_candles=10))
    assert len(compact["candlesOldToNew"]) == 10


def test_snapshot_with_zero_candles_is_safe():
    snap = build_snapshot(make_provider(), SYMBOL, interval="1h", candles_limit=2)
    # دادهٔ ساختگی همیشه حداقل ۲ کندل می‌سازد؛ سنجه‌ها یا None یا مقدار معتبر
    assert snap.indicators["sma50"] is None or isinstance(snap.indicators["sma50"], float)


def test_parse_finding_defensive():
    finding = parse_finding(
        TECHNICAL_AGENT,
        {
            "summary": "روند صعودی ملایم",
            "signals": [
                {"direction": "bullish", "text": "SMA۲۰ بالای SMA۵۰", "strength": "strong"},
                {"direction": "صعودی", "text": "بدون متن؟"},
            ],
            "risks": ["ریسک اول", ""],
            "confidence": "78.9",
            "key_levels": {"supports": ["100", "بد", 200], "resistances": ["invalid", 300]},
        },
    )
    assert finding.status == "ok"
    assert finding.summary == "روند صعودی ملایم"
    assert len(finding.signals) == 2
    assert finding.signals[0].direction == "bullish" and finding.signals[0].strength == "strong"
    assert finding.signals[1].direction == "bullish"  # تشخیص فارسی
    assert finding.signals[1].strength == "moderate"  # پیش‌فرض
    assert finding.risks == ["ریسک اول"]
    assert finding.confidence == 78
    assert finding.key_levels is not None
    assert finding.key_levels["supports"] == [100.0, 200.0]
    assert finding.key_levels["resistances"] == [300.0]


def test_parse_finding_confidence_clamped():
    finding = parse_finding(TECHNICAL_AGENT, {"summary": "x", "confidence": 250})
    assert finding.confidence == 100
    bad = parse_finding(TECHNICAL_AGENT, {"summary": "x", "confidence": "abc"})
    assert bad.confidence is None


class FlakyLLM:
    """LLM ساختگی که برای همهٔ عامل‌ها خطا می‌دهد."""

    model = "flaky"
    base_url = "mock://flaky"

    def complete(self, system: str, user: str) -> str:  # noqa: ARG002
        raise RuntimeError("سرویس در دسترس نیست")


def test_run_agents_failure_is_isolated():
    snap = make_snapshot()
    findings = run_agents(FlakyLLM(), snap)
    assert len(findings) == len(AGENTS)
    assert all(f.status == "failed" for f in findings)
    assert all(f.error for f in findings)


def test_run_agents_with_mock_succeeds():
    snap = make_snapshot()
    findings = run_agents(MockLLMClient(), snap)
    assert len(findings) == 3
    assert all(f.status == "ok" for f in findings)
    keys = [f.key for f in findings]
    assert keys == ["technical", "order_flow", "risk"]
    assert all(f.summary for f in findings)


def test_fallback_report_contains_sections_and_disclaimer():
    snap = make_snapshot()
    findings = [
        AgentFinding(key="technical", title="تحلیل‌گر تکنیکال", summary="روند خنثی", confidence=55),
        AgentFinding(
            key="order_flow", title="تحلیل‌گر جریان سفارش", status="failed", error="قطع ارتباط"
        ),
    ]
    md = fallback_report(snap, findings)
    assert "گزارش تحلیل عمیق" in md
    assert "یافته‌های عامل‌ها" in md
    assert "توصیهٔ معاملاتی نیست" in md
    assert "قطع ارتباط" in md


def test_run_deep_analysis_end_to_end_mock():
    report = run_deep_analysis(
        make_provider(), MockLLMClient(), "btcusdt", interval="4h", candles_limit=80
    )
    assert report.symbol == SYMBOL
    assert report.interval == "4h"
    assert report.demo is True
    assert report.model == "mock-analyst"
    assert len(report.findings) == 3
    assert report.report_status in ("ok", "fallback")
    assert "گزارش تحلیل عمیق" in report.report_md
    assert report.disclaimer.endswith("مسئولیت هر تصمیم با خود کاربر است.")
    data = report.to_dict()
    assert {"findings", "reportMd", "snapshot", "model", "demo"} <= set(data.keys())
    assert data["snapshot"]["symbol"] == SYMBOL


def test_agent_user_prompt_contains_symbol_and_data():
    snap = make_snapshot()
    prompt = agent_user_prompt(AGENTS[0], snap)
    assert "نماد: BTC-USDT" in prompt
    assert "تایم‌فریم: 1h" in prompt
    assert "candlesOldToNew" in prompt
