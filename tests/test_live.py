import json
import pathlib
from decimal import Decimal

import httpx
import pytest

from app.client import OkexClient
from app.demo import DemoProvider
from app.live import CONFIRM_WORD, LiveOrderRejected, LiveOrderService
from app.trade import OkexTradeClient
from tests.fake import default_routes

FIXED_MS = 1_733_374_800_000
PUBLIC = "/api/v1/spot/public/"

WALLET = "/hapi/v1/spot/wallet"
ORDER = "/hapi/v1/spot/order"
CANCEL = "/hapi/v1/spot/cancel"
OPEN = "/hapi/v1/spot/order/open"
HISTORY = "/hapi/v1/spot/order/history"

HAPI_ROUTES: dict[str, object] = {
    WALLET: {
        "code": 100,
        "msg": "OK",
        "data": {
            "wallets": [
                {"asset": "USDT", "balance": "250.5", "frozen": "10"},
                {"asset": "BTC", "balance": "0.5", "frozen": "0"},
            ]
        },
    },
    ORDER: {
        "code": 100,
        "msg": "OK",
        "data": {"id": "E-77", "symbol": "BTC-USDT", "status": "NEW"},
    },
    CANCEL: {"code": 100, "msg": "OK", "data": {"orderId": "E-77"}},
    OPEN: {
        "code": 100,
        "msg": "OK",
        "data": {"orders": [{"id": "E-77", "symbol": "BTC-USDT", "status": "NEW"}]},
    },
    HISTORY: {
        "code": 100,
        "msg": "OK",
        "data": {"orders": [{"id": "E-70", "symbol": "BTC-USDT", "status": "FILLED"}]},
    },
}


class CombinedTransport(httpx.BaseTransport):
    """ترنسپورت ترکیبی: مسیرهای عمومی بازار + مسیرهای hapi معامله (همه جعلی)."""

    def __init__(self, routes: dict[str, object]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        target = self.routes.get(request.url.path)
        if target is None:
            return httpx.Response(404, json={"code": 404, "error": "not found"})
        if isinstance(target, tuple):
            status, payload = target
            return httpx.Response(status, json=payload)
        return httpx.Response(200, json=target)


def make_service(
    tmp_path: pathlib.Path, audit_name: str = "audit.jsonl"
) -> tuple[LiveOrderService, CombinedTransport]:
    routes: dict[str, object] = {**default_routes(), **HAPI_ROUTES}
    transport = CombinedTransport(routes)
    provider = OkexClient(transport=transport, min_request_interval=0)
    trade = OkexTradeClient("k-1234567890", "s-1234567890", transport=transport)
    service = LiveOrderService(trade, provider, tmp_path / audit_name)
    return service, transport


def test_confirm_word_is_exact():
    assert CONFIRM_WORD == "تایید"


def test_execute_without_confirm_never_calls_exchange(tmp_path):
    service, transport = make_service(tmp_path)
    with pytest.raises(LiveOrderRejected, match="تأیید دستی"):
        service.execute("BTC-USDT", "buy", "LIMIT", "0.001", "96450", confirm=None)
    with pytest.raises(LiveOrderRejected):
        service.execute("BTC-USDT", "buy", "LIMIT", "0.001", "96450", confirm="بله")
    # هیچ درخواستی به مسیر معامله صرافی زده نشده باشد
    assert not [r for r in transport.requests if r.url.path == ORDER]
    # لاگ حسابرسی ردّ را ثبت کرده باشد
    audit = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert "rejected_no_confirm" in audit


def test_execute_with_padded_confirm(tmp_path: pathlib.Path) -> None:
    """فاصلهٔ اضافی ابتدا/انتهای واژه پذیرفته می‌شود (رفتار UI)؛ کلمهٔ متفاوت نه."""
    service, transport = make_service(tmp_path)
    result = service.execute("BTC-USDT", "buy", "LIMIT", "0.001", "96450", confirm=" تایید ")
    assert result["ok"] is True
    assert [r for r in transport.requests if r.url.path == ORDER]


def test_demo_provider_refuses_live(tmp_path: pathlib.Path) -> None:
    provider = DemoProvider(now_ms=FIXED_MS)
    routes = {**HAPI_ROUTES}
    trade = OkexTradeClient("k-1234567890", "s-1234567890", transport=CombinedTransport(routes))
    service = LiveOrderService(trade, provider, tmp_path / "audit.jsonl")
    with pytest.raises(LiveOrderRejected, match="حالت نمایشی"):
        service.execute("BTC-USDT", "buy", "LIMIT", "0.001", "96450", confirm=CONFIRM_WORD)


def test_preview_validates_without_exchange(tmp_path):
    service, transport = make_service(tmp_path)
    preview = service.preview("btcusdt", "buy", "LIMIT", "0.001", "96450")  # نرمال‌سازی نماد
    assert preview["symbol"] == "BTC-USDT"
    assert preview["qty"] == "0.001"
    assert preview["confirmWord"] == "تایید"
    # هیچ سفارشی به صرافی زده نشده
    assert not [r for r in transport.requests if r.url.path == ORDER]
    with pytest.raises(LiveOrderRejected, match="نماد"):
        service.preview("BAD-USDT", "buy", "LIMIT", "0.001", "96450")
    with pytest.raises(LiveOrderRejected, match="پشتیبانی نمی‌شود"):
        service.preview("USDT-IRT", "buy", "STOP_LIMIT", "10", "700000", "690000")
    with pytest.raises(LiveOrderRejected, match="minNotional"):
        service.preview("BTC-USDT", "buy", "LIMIT", "0.0001", "96450")


def test_market_becomes_marketable_limit(tmp_path):
    service, _ = make_service(tmp_path)
    preview = service.preview("BTC-USDT", "buy", "MARKET", "0.001")
    # بهترین ask جعلی: 96451 → سقف با ۱٪ بالاتر
    assert preview["marketableCap"] is not None
    assert Decimal(preview["marketableCap"]) > Decimal("96451")
    assert Decimal(preview["notionalHint"]) == Decimal("0.001") * Decimal(preview["marketableCap"])


def test_execute_places_limit_with_confirm(tmp_path):
    service, transport = make_service(tmp_path)
    result = service.execute("BTC-USDT", "buy", "LIMIT", "0.001", "96450", confirm=CONFIRM_WORD)
    assert result["ok"] is True
    assert result["exchange"]["id"] == "E-77"
    assert result["clientOrderId"].startswith("okxapp-")
    order_request = next(r for r in transport.requests if r.url.path == ORDER)
    body = json.loads(order_request.content)
    assert body["type"] == "LIMIT" and body["qt"] == 0.001
    assert body["clientOrderId"] == result["clientOrderId"]
    audit_lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
    row = json.loads(audit_lines[-1])
    assert row["action"] == "placed_order"
    assert row["payload"]["symbol"] == "BTC-USDT"
    # هیچ کلید/رمزی در لاگ حسابرسی نباشد
    raw = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert "k-1234567890" not in raw and "s-1234567890" not in raw


def test_execute_market_sends_marketable_limit(tmp_path):
    service, transport = make_service(tmp_path)
    result = service.execute("BTC-USDT", "buy", "MARKET", "0.001", confirm=CONFIRM_WORD)
    assert result["ok"] is True
    body = json.loads(next(r for r in transport.requests if r.url.path == ORDER).content)
    assert body["type"] == "LIMIT"  # MARKET → لیمیت قابل‌اجرا (درس واقعی مستندات)
    assert body["price"] > 96451


def test_cancel_requires_confirm(tmp_path):
    service, transport = make_service(tmp_path)
    with pytest.raises(LiveOrderRejected, match="تأیید دستی"):
        service.cancel("BTC-USDT", "E-77", confirm=None)
    assert not [r for r in transport.requests if r.url.path == CANCEL]
    result = service.cancel("BTC-USDT", "E-77", confirm=CONFIRM_WORD)
    assert result["ok"] is True


def test_balances_view(tmp_path):
    service, _ = make_service(tmp_path)
    view = service.balances_view()
    rows = {row["asset"]: row for row in view["balances"]}
    assert rows["USDT"]["balance"] == "250.5"
    assert rows["USDT"]["frozen"] == "10"
    assert "تفسیر" in view["note"]


def test_orders_view(tmp_path):
    service, _ = make_service(tmp_path)
    view = service.orders_view("BTC-USDT")
    assert view["open"][0]["id"] == "E-77"
    assert view["history"][0]["status"] == "FILLED"
