import base64
import hashlib
import hmac
import json
import unittest.mock as mock
from decimal import Decimal

import httpx

from app.trade import OkexTradeClient, TradeAuthError, TradeError, generate_client_order_id

WALLET = "/hapi/v1/spot/wallet"
ORDER = "/hapi/v1/spot/order"
CANCEL = "/hapi/v1/spot/cancel"
OPEN = "/hapi/v1/spot/order/open"
HISTORY = "/hapi/v1/spot/order/history"


class FakeTransport(httpx.BaseTransport):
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


def default_routes() -> dict[str, object]:
    return {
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


def make_trade(routes: dict[str, object] | None = None) -> tuple[OkexTradeClient, FakeTransport]:
    all_routes = default_routes()
    if routes:
        all_routes.update(routes)
    transport = FakeTransport(all_routes)
    client = OkexTradeClient("test-key-000", "test-secret-000", transport=transport)
    return client, transport


def test_signature_format_is_verifiable():
    """بردار امضا باید دقیقاً فرمول مستندشده باشد — بردار قطعی و ثابت."""
    client, _ = make_trade()
    body = b'{"a":1}'
    with mock.patch("app.trade.time.time", return_value=1700000000.0):
        headers = client._signature_headers("POST", "/hapi/v1/spot/order", body)
    timestamp = "1700000000000"
    message = f"POST\n/hapi/v1/spot/order\n{timestamp}\n" + base64.b64encode(body).decode()
    expected = hmac.new(b"test-secret-000", message.encode(), hashlib.sha256).hexdigest()
    assert headers["x-signature"] == expected
    assert headers["x-api-key"] == "test-key-000"
    assert headers["x-timestamp"] == timestamp


def test_get_signature_includes_query():
    client, _ = make_trade()
    target = "/hapi/v1/spot/order/open?symbol=BTC-USDT"
    with mock.patch("app.trade.time.time", return_value=1700000000.0):
        headers = client._signature_headers("GET", target, None)
    message = f"GET\n{target}\n1700000000000"
    expected = hmac.new(b"test-secret-000", message.encode(), hashlib.sha256).hexdigest()
    assert headers["x-signature"] == expected


def test_balances_parse():
    client, _ = make_trade()
    with client:
        balances = client.balances()
    assert balances["USDT"] == (Decimal("250.5"), Decimal("10"))
    assert balances["BTC"][0] == Decimal("0.5")


def test_place_limit_sends_signed_post_with_correct_body():
    client, transport = make_trade()
    with client:
        answer = client.place_limit(
            "BTC-USDT",
            "buy",
            Decimal("0.001"),
            Decimal("96450.5"),
            client_order_id="okxapp-123",
        )
    assert answer["id"] == "E-77"
    request = next(r for r in transport.requests if r.url.path == ORDER)
    assert request.method == "POST"
    assert "x-api-key" in request.headers and "x-signature" in request.headers
    body = json.loads(request.content)
    assert body["symbol"] == "BTC-USDT"
    assert body["side"] == "BUY"
    assert body["type"] == "LIMIT"
    assert body["qt"] == 0.001
    assert body["price"] == 96450.5
    assert body["clientOrderId"] == "okxapp-123"


def test_stop_types_mapping():
    client, transport = make_trade()
    with client:
        client.place_limit(
            "BTC-USDT",
            "sell",
            Decimal("0.001"),
            Decimal("95000"),
            order_type="STOP_LIMIT",
            stop_price=Decimal("96000"),
        )
        client.place_limit(
            "BTC-USDT",
            "sell",
            Decimal("0.001"),
            Decimal("95000"),
            order_type="STOP_MARKET",
            stop_price=Decimal("96000"),
        )
    bodies = [json.loads(r.content) for r in transport.requests if r.url.path == ORDER]
    assert bodies[0]["type"] == "STOP_LOSS_LIMIT" and bodies[0]["stopPrice"] == 96000
    assert bodies[1]["type"] == "STOP_LOSS"


def test_unsupported_type_refused_locally():
    client, _ = make_trade()
    with client:
        try:
            client.place_limit("BTC-USDT", "buy", Decimal("1"), Decimal("1"), order_type="MARKET")
        except TradeError as exc:
            assert "پشتیبانی نمی‌شود" in str(exc)
        else:
            raise AssertionError("باید خطا بدهد")


def test_no_retry_on_order_endpoint():
    client, transport = make_trade({ORDER: (500, {"code": 500, "msg": "خطای داخلی"})})
    with client:
        try:
            client.place_limit("BTC-USDT", "buy", Decimal("0.001"), Decimal("96450"))
        except TradeError:
            pass
        else:
            raise AssertionError("باید خطا بدهد")
    posts = [r for r in transport.requests if r.url.path == ORDER]
    assert len(posts) == 1  # attempts=1 — سفارش هرگز خودکار retry نمی‌شود


def test_auth_error_401():
    client, _ = make_trade({ORDER: (401, {"code": 401, "error": "bad signature"})})
    with client:
        try:
            client.place_limit("BTC-USDT", "buy", Decimal("0.001"), Decimal("96450"))
        except TradeAuthError:
            pass
        else:
            raise AssertionError("باید TradeAuthError بدهد")


def test_cancel_and_lists():
    client, transport = make_trade()
    with client:
        client.cancel("BTC-USDT", "E-77")
        opened = client.open_orders("BTC-USDT")
        history = client.order_history("BTC-USDT", 10)
    cancel_req = next(r for r in transport.requests if r.url.path == CANCEL)
    assert json.loads(cancel_req.content) == {"orderId": "E-77", "symbol": "BTC-USDT"}
    assert opened and opened[0]["id"] == "E-77"
    assert history and history[0]["status"] == "FILLED"
    open_req = next(r for r in transport.requests if r.url.path == OPEN)
    assert "symbol=BTC-USDT" in str(open_req.url)


def test_missing_keys_rejected():
    try:
        OkexTradeClient("", "")
    except TradeError:
        pass
    else:
        raise AssertionError("باید خطا بدهد")


def test_client_order_id_format():
    cid = generate_client_order_id(now_ms=1_700_000_000_000)
    assert cid.startswith("okxapp-1700000000000-")
    assert len(cid) <= 32
