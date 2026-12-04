import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.paper.engine import PaperEngine
from app.paper.models import PaperOrderRejected
from app.paper.store import PaperStore
from tests.fake import BTC_TICKER, FakeTransport, default_routes, make_client

FIXED_MS = 1_733_374_800_000

PUBLIC_PREFIX = "/api/v1/spot/public/"


def make_engine(
    tmp_path: Path, fee_pct: float = 0.0, routes: dict[str, Any] | None = None
) -> tuple[PaperEngine, FakeTransport]:
    client, transport = make_client(routes=routes)
    store = PaperStore(tmp_path / "paper_state.json")
    engine = PaperEngine(
        client,
        store,
        fee_pct=fee_pct,
        start_usdt=Decimal("1000"),
        start_irt=Decimal("500000000"),
        clock=lambda: FIXED_MS,
    )
    return engine, transport


def test_seed_balances(tmp_path):
    engine, _ = make_engine(tmp_path)
    acc = engine.account(refresh=False)
    assert acc["balances"]["USDT"]["free"] == "1000"
    assert acc["balances"]["IRT"]["free"] == "500000000"
    assert acc["paper"] is True


def test_market_buy_fills_from_book(tmp_path):
    engine, _ = make_engine(tmp_path)
    order = engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.001")
    assert order.status == "FILLED"
    assert order.avg_fill_price == Decimal("96451.0")  # بهترین ask
    acc = engine.account(refresh=False)
    assert acc["balances"]["BTC"]["free"] == "0.001"
    assert Decimal(acc["balances"]["USDT"]["free"]) == Decimal("1000") - Decimal("96.451")


def test_market_buy_fee_accounting(tmp_path):
    engine, _ = make_engine(tmp_path, fee_pct=0.1)
    order = engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.001")
    assert order.fee_paid == Decimal("96.451") * Decimal("0.001")  # 0.1٪ از ناتینال
    acc = engine.account(refresh=False)
    assert (
        Decimal(acc["balances"]["USDT"]["free"])
        == Decimal("1000") - Decimal("96.451") - order.fee_paid
    )


def test_market_buy_insufficient_depth_rejected(tmp_path):
    routes = default_routes()
    # دفتر کم‌عمق در محدودهٔ ناتینال مجاز (۵۰هزار): عمق کل ۰٫۲ < ۰٫۵ درخواستی
    routes[PUBLIC_PREFIX + "books"] = {
        "id": 9,
        "bids": [["96450.0", "1.0"]],
        "asks": [["96451.0", "0.1"], ["96452.0", "0.1"]],
    }
    engine, _ = make_engine(tmp_path, routes=routes)
    with pytest.raises(PaperOrderRejected, match="عمق"):
        engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.5")


def test_market_sell_without_holdings_rejected(tmp_path):
    engine, _ = make_engine(tmp_path)
    with pytest.raises(PaperOrderRejected, match="موجودی"):
        engine.place_order("BTC-USDT", "sell", "MARKET", qty="0.001")


def test_market_sell_realized_pnl(tmp_path):
    engine, _ = make_engine(tmp_path)
    engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.001")  # مبنای 96.451
    order = engine.place_order("BTC-USDT", "sell", "MARKET", qty="0.001")  # بهترین bid 96450
    assert order.status == "FILLED"
    acc = engine.account(refresh=False)
    # realized = 96.450 − 96.451
    assert Decimal(acc["realizedPnl"]["USDT"]) == Decimal("-0.001")


def test_limit_buy_rests_then_fills_on_cross(tmp_path):
    routes = default_routes()
    engine, _ = make_engine(tmp_path, routes=routes)
    order = engine.place_order("BTC-USDT", "buy", "LIMIT", qty="0.001", price="96450")
    assert order.status == "OPEN"  # زیر بهترین ask → باز می‌ماند
    acc = engine.account(refresh=False)
    assert Decimal(acc["balances"]["USDT"]["locked"]) == Decimal("96.45")
    assert Decimal(acc["balances"]["USDT"]["free"]) == Decimal("1000") - Decimal("96.45")
    # دفتر را تغییر می‌دهیم تا کراس شود
    routes[PUBLIC_PREFIX + "books"] = {
        "id": 2,
        "bids": [["96450.0", "2.0"]],
        "asks": [["96450.0", "1.0"], ["96451.0", "1.0"]],
    }
    events = engine.refresh()
    assert any(e["type"] == "filled" for e in events)
    refreshed = engine.orders()
    assert refreshed and refreshed[0].status == "FILLED"
    assert refreshed[0].avg_fill_price == Decimal("96450.0")
    acc = engine.account(refresh=False)
    assert acc["balances"]["USDT"]["locked"] == "0"
    assert acc["balances"]["BTC"]["free"] == "0.001"


def test_limit_buy_partial_fill_then_complete(tmp_path):
    routes = default_routes()
    # دفتر کم‌عمق: مجموع asks زیر سقف لیمیت فقط ۰٫۰۰۴ است → پر شدن جزئی ۰٫۰۰۴ از ۰٫۰۰۵
    routes[PUBLIC_PREFIX + "books"] = {
        "id": 3,
        "bids": [["96450.0", "1.0"]],
        "asks": [["96451.0", "0.002"], ["96452.0", "0.002"], ["97000.0", "5.0"]],
    }
    engine, _ = make_engine(tmp_path, routes=routes)
    order = engine.place_order("BTC-USDT", "buy", "LIMIT", qty="0.005", price="96452")
    assert order.status == "OPEN"
    assert sum(f.qty for f in order.fills) == Decimal("0.004")
    # عمق بیشتر زیر سقف اضافه می‌شود
    routes[PUBLIC_PREFIX + "books"] = {
        "id": 4,
        "bids": [["96450.0", "1.0"]],
        "asks": [["96451.5", "1.0"], ["97000.0", "5.0"]],
    }
    engine.refresh()
    refreshed = engine.orders()
    assert refreshed[0].status == "FILLED"
    assert sum(f.qty for f in refreshed[0].fills) == Decimal("0.005")


def test_limit_buy_immediate_cross(tmp_path):
    engine, _ = make_engine(tmp_path)
    order = engine.place_order("BTC-USDT", "buy", "LIMIT", qty="0.001", price="96451")
    assert order.status == "FILLED"  # بهترین ask برابر لیمیت → بلافاصله پر
    assert order.avg_fill_price == Decimal("96451.0")


def test_limit_lock_released_on_better_prices(tmp_path):
    routes = default_routes()
    engine, _ = make_engine(tmp_path, routes=routes)
    # لیمیت بالاتر از بازار → پر شدن در قیمت‌های بهتر از لیمیت → قفل باقی‌مانده به آزاد برمی‌گردد
    routes[PUBLIC_PREFIX + "books"] = {
        "id": 4,
        "bids": [["96400.0", "1.0"]],
        "asks": [["96000.0", "2.0"], ["96100.0", "2.0"]],
    }
    order = engine.place_order("BTC-USDT", "buy", "LIMIT", qty="0.0005", price="96400")
    assert order.status == "FILLED"
    acc = engine.account(refresh=False)
    assert acc["balances"]["USDT"]["locked"] == "0"
    # 0.0005 × 96000 = 48 USDT خرج شده و باقی قفل (به قیمت لیمیت) به آزاد برگشته است
    assert Decimal(acc["balances"]["USDT"]["free"]) == Decimal("1000") - Decimal("48")


def test_cancel_releases_lock(tmp_path):
    engine, _ = make_engine(tmp_path)
    order = engine.place_order("BTC-USDT", "buy", "LIMIT", qty="0.001", price="96450")
    canceled = engine.cancel_order(order.id)
    assert canceled.status == "CANCELED"
    acc = engine.account(refresh=False)
    assert acc["balances"]["USDT"]["locked"] == "0"
    assert Decimal(acc["balances"]["USDT"]["free"]) == Decimal("1000")


def test_stop_buy_triggers_and_fills(tmp_path):
    routes = default_routes()
    engine, _ = make_engine(tmp_path, routes=routes)
    order = engine.place_order("BTC-USDT", "buy", "STOP_MARKET", qty="0.001", stop_price="97000")
    assert order.status == "OPEN" and not order.stop_triggered
    events = engine.refresh()  # آخرین قیمت 96450.5 < تریگر
    assert events == []
    # آخرین قیمت بالا می‌رود
    routes[PUBLIC_PREFIX + "ticker/BTC-USDT"] = {**BTC_TICKER, "lastPrice": "97010"}
    events = engine.refresh()
    assert any(e["type"] == "triggered" for e in events)
    assert any(e["type"] == "filled" for e in events)
    refreshed = engine.orders()
    assert refreshed[0].status == "FILLED"
    assert refreshed[0].stop_triggered is True
    acc = engine.account(refresh=False)
    assert acc["balances"]["BTC"]["free"] == "0.001"
    assert acc["balances"]["USDT"]["locked"] == "0"


def test_sell_stop_limit_converts_to_limit(tmp_path):
    routes = default_routes()
    engine, _ = make_engine(tmp_path, routes=routes)
    engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.001")  # دارایی
    order = engine.place_order(
        "BTC-USDT", "sell", "STOP_LIMIT", qty="0.001", price="96000", stop_price="96000"
    )
    assert order.status == "OPEN"
    routes[PUBLIC_PREFIX + "ticker/BTC-USDT"] = {**BTC_TICKER, "lastPrice": "95900"}
    events = engine.refresh()
    assert any(e["type"] == "triggered" for e in events)
    refreshed = engine.orders()
    assert (
        refreshed[0].status == "OPEN"
    )  # به LIMIT باز تبدیل شد (bid 96450 > 96000 → هنوز کراس نیست)
    assert refreshed[0].stop_triggered is True
    # کراس: bids پایین می‌آیند
    routes[PUBLIC_PREFIX + "books"] = {
        "id": 5,
        "bids": [["96000.0", "1.0"]],
        "asks": [["96001.0", "1.0"]],
    }
    engine.refresh()
    refreshed = engine.orders()
    assert refreshed[0].status == "FILLED"
    assert refreshed[0].avg_fill_price == Decimal("96000.0")


def test_min_notional_rejected(tmp_path):
    engine, _ = make_engine(tmp_path)
    with pytest.raises(PaperOrderRejected, match="minNotional"):
        engine.place_order("BTC-USDT", "buy", "LIMIT", qty="0.0001", price="96450")


def test_max_notional_rejected(tmp_path):
    engine, _ = make_engine(tmp_path)
    with pytest.raises(PaperOrderRejected, match="maxNotional"):
        engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.6")  # ~58k > 50k


def test_price_tick_rejected_and_qty_floored(tmp_path):
    engine, _ = make_engine(tmp_path)
    with pytest.raises(PaperOrderRejected, match="مضرب"):
        engine.place_order("BTC-USDT", "buy", "LIMIT", qty="0.001", price="96450.05")
    order = engine.place_order("BTC-USDT", "buy", "LIMIT", qty="0.00145", price="96450")
    assert order.qty == Decimal("0.0014")  # گردش به پایین روی تیک 0.0001


def test_unsupported_order_type_rejected(tmp_path):
    engine, _ = make_engine(tmp_path)
    with pytest.raises(PaperOrderRejected, match="پشتیبانی نمی‌شود"):
        engine.place_order("USDT-IRT", "buy", "STOP_MARKET", qty="10", stop_price="700000")


def test_is_trade_false_rejected(tmp_path):
    routes = default_routes()
    routes[PUBLIC_PREFIX + "pairs"] = [
        {**routes[PUBLIC_PREFIX + "pairs"][0], "isTrade": False},
        *routes[PUBLIC_PREFIX + "pairs"][1:],
    ]
    engine, _ = make_engine(tmp_path, routes=routes)
    with pytest.raises(PaperOrderRejected, match="غیرقابل معامله"):
        engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.001")


def test_unknown_symbol_rejected(tmp_path):
    routes = default_routes()
    del routes[PUBLIC_PREFIX + "pairs"]  # pairs بدون BTC → یافت نشد
    routes[PUBLIC_PREFIX + "pairs"] = []
    engine, _ = make_engine(tmp_path, routes=routes)
    with pytest.raises(PaperOrderRejected, match="یافت نشد"):
        engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.001")


def test_state_persists_across_engines(tmp_path):
    engine1, _ = make_engine(tmp_path)
    order = engine1.place_order("BTC-USDT", "buy", "LIMIT", qty="0.001", price="96450")
    engine2, _ = make_engine(tmp_path)
    acc = engine2.account(refresh=False)
    assert any(o["id"] == order.id for o in acc["openOrders"])
    assert Decimal(acc["balances"]["USDT"]["locked"]) == Decimal("96.45")


def test_engine_only_public_requests(tmp_path):
    engine, transport = make_engine(tmp_path)
    engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.001")
    engine.account()
    assert transport.requests
    for request in transport.requests:
        assert request.method == "GET"
        assert request.url.path.startswith(PUBLIC_PREFIX)
        headers = {k.lower() for k in request.headers.keys()}
        assert not ({"x-api-key", "x-signature", "x-timestamp"} & headers)


def test_holdings_unrealized_pnl(tmp_path):
    engine, _ = make_engine(tmp_path)
    engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.001")  # مبنای 96.451
    acc = engine.account(refresh=False)
    holdings = {h["currency"]: h for h in acc["holdings"]}
    assert "BTC" in holdings
    btc = holdings["BTC"]
    assert btc["price"] == "96450.5"  # آخرین قیمت تیکر
    assert btc["quote"] == "USDT"
    assert Decimal(btc["avgCost"]) == Decimal("96451.0")
    assert Decimal(btc["unrealizedPnl"]) == (Decimal("96450.5") - Decimal("96451")) * Decimal(
        "0.001"
    )


def test_reset(tmp_path):
    engine, _ = make_engine(tmp_path)
    engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.001")
    result = engine.reset()
    assert result["reset"] is True
    acc = engine.account(refresh=False)
    assert acc["balances"]["USDT"]["free"] == "1000"
    assert acc["orderHistory"] == []
    assert acc["holdings"] == []


def test_store_roundtrip_and_atomic_files(tmp_path):
    engine, _ = make_engine(tmp_path)
    engine.place_order("BTC-USDT", "buy", "MARKET", qty="0.001")
    state = json.loads((tmp_path / "paper_state.json").read_text(encoding="utf-8"))
    assert state["version"] == 1
    assert state["counter"] == 1
    assert state["orders"][0]["status"] == "FILLED"
    engine.place_order("BTC-USDT", "buy", "LIMIT", qty="0.001", price="96450")
    # پس از دومین ذخیره، نسخهٔ قبلی به‌عنوان پشتیبان نگه داشته شده است
    assert (tmp_path / "paper_state.json.bak").exists()
