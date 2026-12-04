import pytest
from fastapi.testclient import TestClient

from app.client import OkexClient
from app.config import get_settings
from app.keys import KEY_EXCHANGE_API, KEY_EXCHANGE_SECRET, KEY_LLM, RuntimeKeyStore
from app.live import LiveOrderService
from app.paper.store import PaperStore
from app.server import (
    app,
    get_live_service,
    get_paper_store,
    get_provider,
    get_runtime_keys,
)
from app.trade import OkexTradeClient
from tests.fake import default_routes, make_client
from tests.test_live import HAPI_ROUTES, CombinedTransport


@pytest.fixture()
def keys_api(tmp_path, monkeypatch):
    """سرور بدون کلید — برای آزمون جریان «دریافت کلید از کاربر در زمان اجرا»."""
    client, _transport = make_client()
    app.dependency_overrides[get_provider] = lambda: client
    monkeypatch.delenv("OKEX_LLM_API_KEY", raising=False)
    monkeypatch.setenv("OKEX_KEYS_PATH", str(tmp_path / "keys.json"))
    get_settings.cache_clear()
    get_runtime_keys.cache_clear()
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()
    get_settings.cache_clear()
    get_runtime_keys.cache_clear()


@pytest.fixture()
def live_api(tmp_path, monkeypatch):
    """سرور با کلیدهای زمان اجرا (ذخیره‌شده در فایل tmp) و سرویس معاملهٔ واقعی فعال."""
    transport = CombinedTransport({**default_routes(), **HAPI_ROUTES})
    provider = OkexClient(transport=transport, min_request_interval=0)
    trade = OkexTradeClient("k-1234567890", "s-1234567890", transport=transport)
    service = LiveOrderService(trade, provider, tmp_path / "audit.jsonl")
    monkeypatch.delenv("OKEX_LLM_API_KEY", raising=False)
    monkeypatch.setenv("OKEX_KEYS_PATH", str(tmp_path / "keys.json"))
    get_settings.cache_clear()
    get_runtime_keys.cache_clear()
    keys = RuntimeKeyStore(tmp_path / "keys.json")
    keys.save(
        {
            KEY_EXCHANGE_API: "k-1234567890",
            KEY_EXCHANGE_SECRET: "s-1234567890",
            KEY_LLM: "sk-or-v1-demo",
        }
    )
    app.dependency_overrides[get_provider] = lambda: provider
    app.dependency_overrides[get_paper_store] = lambda: PaperStore(tmp_path / "paper_state.json")
    app.dependency_overrides[get_live_service] = lambda: service
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()
    get_settings.cache_clear()
    get_runtime_keys.cache_clear()


def test_keys_flow_end_to_end(keys_api, tmp_path):
    # ۱) بدون کلید
    status = keys_api.get("/api/keys/status").json()
    assert status["llmKey"]["set"] is False
    # ۲) کاربر کلید می‌دهد (در زمان اجرا)
    r = keys_api.post("/api/keys", json={"llmKey": "sk-or-v1-user-key-1234567890"})
    assert r.status_code == 200
    assert r.json()["saved"] is True
    # ۳) وضعیت پوشیده — مقدار کامل هرگز برنمی‌گردد
    status = keys_api.get("/api/keys/status").json()
    assert status["llmKey"]["set"] is True
    assert status["llmKey"]["source"] == "file"
    assert status["llmKey"]["masked"] == "sk-o••••7890"
    # ۴) فایل در مسیر درست (tmp) ذخیره شده
    raw = (tmp_path / "keys.json").read_text(encoding="utf-8")
    assert "sk-or-v1-user-key-1234567890" in raw
    # ۵) حذف
    r = keys_api.delete("/api/keys/llmKey")
    assert r.status_code == 200
    assert keys_api.get("/api/keys/status").json()["llmKey"]["set"] is False


def test_keys_unknown_name_rejected(keys_api):
    r = keys_api.post("/api/keys", json={"hackerKey": "x"})
    assert r.status_code == 422  # pydantic: فیلد ناشناخته ممنوع


def test_keys_delete_unknown_route(keys_api):
    assert keys_api.delete("/api/keys/notAKey").status_code == 400


def test_live_status_without_service(keys_api):
    body = keys_api.get("/api/live/status").json()
    assert body["available"] is False
    assert body["exchangeKeysSet"] is False
    assert body["confirmWord"] == "تایید"


def test_live_endpoints_require_service(keys_api):
    body = {"symbol": "BTC-USDT", "side": "buy", "type": "LIMIT", "qty": "0.001", "price": "96450"}
    assert keys_api.post("/api/live/order", json=body).status_code == 503
    assert keys_api.get("/api/live/balances").status_code == 503


def test_live_preview_flow(live_api):
    r = live_api.post(
        "/api/live/preview",
        json={
            "symbol": "btcusdt",
            "side": "buy",
            "type": "LIMIT",
            "qty": "0.001",
            "price": "96450",
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["symbol"] == "BTC-USDT"
    assert data["confirmWord"] == "تایید"
    assert "واقعی" in data["warning"]


def test_live_order_requires_exact_confirm(live_api, tmp_path):
    body = {"symbol": "BTC-USDT", "side": "buy", "type": "LIMIT", "qty": "0.001", "price": "96450"}
    r = live_api.post("/api/live/order", json={**body, "confirm": "بله"})
    assert r.status_code == 400
    assert "تأیید" in r.json()["detail"]
    r = live_api.post("/api/live/order", json={**body, "confirm": "تایید"})
    assert r.status_code == 200
    assert r.json()["exchange"]["id"] == "E-77"
    audit = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert "placed_order" in audit
    assert "k-1234567890" not in audit  # هیچ کلیدی در حسابرسی


def test_live_order_empty_confirm_is_400(live_api):
    r = live_api.post(
        "/api/live/order",
        json={
            "symbol": "BTC-USDT",
            "side": "buy",
            "type": "LIMIT",
            "qty": "0.001",
            "price": "96450",
        },
    )
    assert r.status_code == 400


def test_live_balances_and_orders(live_api):
    r = live_api.get("/api/live/balances")
    assert r.status_code == 200
    rows = {row["asset"]: row for row in r.json()["balances"]}
    assert rows["USDT"]["balance"] == "250.5"
    r = live_api.get("/api/live/orders?symbol=BTC-USDT")
    assert r.status_code == 200
    assert r.json()["open"][0]["id"] == "E-77"


def test_paper_still_works_alongside_live(live_api):
    """شبیه‌سازی و معاملهٔ واقعی همزمان و مستقل‌اند."""
    r = live_api.post(
        "/api/paper/order",
        json={"symbol": "BTC-USDT", "side": "buy", "type": "MARKET", "qty": "0.001"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "FILLED"
    assert live_api.get("/api/paper/account?refresh=false").json()["paper"] is True
