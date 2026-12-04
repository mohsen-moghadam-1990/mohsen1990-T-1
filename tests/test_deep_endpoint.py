import pytest
from fastapi.testclient import TestClient

from app.demo import DemoProvider
from app.llm.client import MockLLMClient
from app.server import app, get_llm_client, get_provider

NOW = 1_733_374_800_000


@pytest.fixture()
def demo_api():
    app.dependency_overrides[get_provider] = lambda: DemoProvider(now_ms=NOW)
    app.dependency_overrides[get_llm_client] = lambda: MockLLMClient()
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


@pytest.fixture()
def no_llm_api():
    app.dependency_overrides[get_provider] = lambda: DemoProvider(now_ms=NOW)
    app.dependency_overrides[get_llm_client] = lambda: None
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


def test_llm_status_demo(demo_api):
    body = demo_api.get("/api/llm-status").json()
    assert body["configured"] is True
    assert body["demo"] is True
    assert body["model"] == "mock-analyst"
    assert body["apiKeySet"] is False


def test_llm_status_not_configured(no_llm_api):
    body = no_llm_api.get("/api/llm-status").json()
    assert body["configured"] is False
    assert body["model"] is None
    assert body["apiKeySet"] is False


def test_deep_analysis_demo_flow(demo_api):
    r = demo_api.post("/api/deep-analysis/btcusdt?interval=1h&candles=100")
    assert r.status_code == 200
    data = r.json()
    assert data["symbol"] == "BTC-USDT"
    assert data["demo"] is True
    assert data["reportStatus"] in ("ok", "fallback")
    assert len(data["findings"]) == 3
    assert all(f["status"] == "ok" for f in data["findings"])
    assert "گزارش تحلیل عمیق" in data["reportMd"]
    assert "توصیهٔ معاملاتی نیست" in data["disclaimer"]
    assert data["snapshot"]["symbol"] == "BTC-USDT"
    # هیچ مقدار کلید/توکن/هدر احراز هویتی در پاسخ نباشد (نام متغیر محیطی اشکالی ندارد)
    text = r.text.lower()
    for marker in ("bearer ", "sk-", "authorization:", "x-api-key", "x-signature"):
        assert marker not in text


def test_deep_analysis_bad_interval(demo_api):
    r = demo_api.post("/api/deep-analysis/BTC-USDT?interval=2h")
    assert r.status_code == 400


def test_deep_analysis_without_llm_is_503_with_guidance(no_llm_api):
    r = no_llm_api.post("/api/deep-analysis/BTC-USDT?interval=1h")
    assert r.status_code == 503
    assert "OKEX_LLM_API_KEY" in r.json()["detail"]


def test_deep_analysis_candles_out_of_range(demo_api):
    assert demo_api.post("/api/deep-analysis/BTC-USDT?candles=10").status_code == 422
