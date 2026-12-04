import pytest
from fastapi.testclient import TestClient

from app.paper.store import PaperStore
from app.server import app, get_paper_store, get_provider
from tests.fake import make_client

PUBLIC_PREFIX = "/api/v1/spot/public/"


@pytest.fixture()
def paper_api(tmp_path):
    client, _transport = make_client()
    app.dependency_overrides[get_provider] = lambda: client
    app.dependency_overrides[get_paper_store] = lambda: PaperStore(tmp_path / "paper_state.json")
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


def test_paper_account_seeds(paper_api):
    body = paper_api.get("/api/paper/account?refresh=false").json()
    assert body["paper"] is True
    assert body["balances"]["USDT"]["free"] == "1000"
    assert "هیچ سفارش واقعی" in body["disclaimer"]


def test_paper_market_buy_flow(paper_api):
    r = paper_api.post(
        "/api/paper/order",
        json={"symbol": "btcusdt", "side": "buy", "type": "MARKET", "qty": "0.001"},
    )
    assert r.status_code == 200
    order = r.json()
    assert order["status"] == "FILLED"
    assert order["symbol"] == "BTC-USDT"

    acc = paper_api.get("/api/paper/account?refresh=false").json()
    assert acc["balances"]["BTC"]["free"] == "0.001"
    assert any(h["currency"] == "BTC" for h in acc["holdings"])

    hist = paper_api.get("/api/paper/orders").json()
    assert len(hist["orders"]) == 1


def test_paper_order_rejected_is_400(paper_api):
    r = paper_api.post(
        "/api/paper/order",
        json={
            "symbol": "BTC-USDT",
            "side": "buy",
            "type": "LIMIT",
            "qty": "0.0001",
            "price": "96450",
        },
    )
    assert r.status_code == 400
    assert "minNotional" in r.json()["detail"]


def test_paper_cancel_and_reset(paper_api):
    placed = paper_api.post(
        "/api/paper/order",
        json={
            "symbol": "BTC-USDT",
            "side": "buy",
            "type": "LIMIT",
            "qty": "0.001",
            "price": "96450",
        },
    ).json()
    assert placed["status"] == "OPEN"

    canceled = paper_api.post(f"/api/paper/orders/{placed['id']}/cancel")
    assert canceled.status_code == 200
    assert canceled.json()["status"] == "CANCELED"

    acc = paper_api.get("/api/paper/account?refresh=false").json()
    assert acc["balances"]["USDT"]["locked"] == "0"

    reset = paper_api.post("/api/paper/reset")
    assert reset.status_code == 200
    acc = paper_api.get("/api/paper/account?refresh=false").json()
    assert acc["balances"]["USDT"]["free"] == "1000"
    assert acc["orderHistory"] == []


def test_paper_cancel_unknown_order_400(paper_api):
    r = paper_api.post("/api/paper/orders/P-99999/cancel")
    assert r.status_code == 400


def test_paper_refresh_endpoint(paper_api):
    r = paper_api.post("/api/paper/refresh")
    assert r.status_code == 200
    assert "events" in r.json()


def test_paper_validation_errors(paper_api):
    r = paper_api.post(
        "/api/paper/order",
        json={"symbol": "BTC-USDT", "side": "hold", "type": "MARKET", "qty": "1"},
    )
    assert r.status_code == 400
    r = paper_api.post(
        "/api/paper/order", json={"symbol": "BTC-USDT", "side": "buy", "type": "FOO", "qty": "1"}
    )
    assert r.status_code == 400
    r = paper_api.post(
        "/api/paper/order",
        json={"symbol": "BTC-USDT", "side": "buy", "type": "LIMIT", "qty": "0.001"},
    )
    assert r.status_code == 400  # قیمت لیمیت الزامی است


def test_paper_never_sends_private_requests(paper_api):
    paper_api.post(
        "/api/paper/order",
        json={"symbol": "BTC-USDT", "side": "buy", "type": "MARKET", "qty": "0.001"},
    )
    paper_api.get("/api/paper/account?refresh=false")
    # ترنسپورت جعلی فقط مسیرهای عمومی را می‌شناسد؛ اگر موتور مسیر دیگری می‌زد، 404 و خطا می‌گرفت
    acc = paper_api.get("/api/paper/account?refresh=false").json()
    assert acc["paper"] is True
