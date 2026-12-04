"""آزمون‌های پایش خودکار استراتژی — TP/SL روی تیکر عمومی؛ کاملاً آفلاین، بدون سفارش."""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.alerts import AlertStore
from app.monitor import (
    KIND_SL,
    KIND_TP,
    POS_SL_HIT,
    POS_TP_HIT,
    POS_WATCHING,
    StrategyPosition,
    StrategyPositionStore,
    evaluate_positions,
    run_strategy_monitor,
)
from app.server import (
    app,
    get_alert_store,
    get_paper_store,
    get_position_store,
    get_provider,
    get_strategy_store,
)
from app.strategy import StrategyKPIs, tp_sl_prices
from tests.fake import default_routes, make_client
from tests.test_strategy import make_provider

PUBLIC = "/api/v1/spot/public/"
NOW = 1_700_000_000_000


def pos(
    side: str = "long",
    entry: str = "100",
    tp: str | None = None,
    sl: str | None = None,
    **kw: Any,
) -> StrategyPosition:
    """موقعیت آزمایشی: پیش‌فرض لانگ ورود ۱۰۰ با TP ۲٪ و SL ۱٪ (فرمول واقعی tp_sl_prices)."""
    kpis = StrategyKPIs(Decimal("2"), Decimal("1"))
    e = Decimal(entry)
    tp_d = Decimal(tp) if tp else tp_sl_prices(e, side, kpis)[0]
    sl_d = Decimal(sl) if sl else tp_sl_prices(e, side, kpis)[1]
    return StrategyPosition(
        symbol="BTC-USDT", side=side, entry_price=e, tp_price=tp_d, sl_price=sl_d, **kw
    )


def provider_with_last(last: str) -> Any:
    routes = default_routes()
    routes[PUBLIC + "ticker/BTC-USDT"] = {
        "symbol": "BTC-USDT",
        "lastPrice": last,
        "priceChangePercent": "1.0",
    }
    client, _t = make_client(routes=routes)
    return client


# ---------------- فرمول مشترک ----------------


def test_tp_sl_prices_math() -> None:
    kpis = StrategyKPIs(Decimal("2.5"), Decimal("1"))
    tp, sl = tp_sl_prices(Decimal("100"), "long", kpis)
    assert tp == Decimal("102.5") and sl == Decimal("99")
    tp, sl = tp_sl_prices(Decimal("100"), "short", kpis)
    assert tp == Decimal("97.5") and sl == Decimal("101")
    with pytest.raises(ValueError):
        tp_sl_prices(Decimal("100"), "up", kpis)


# ---------------- ارزیابی موقعیت‌ها ----------------


def test_long_tp_hit_creates_info_event_and_resolves() -> None:
    p = pos(side="long", entry="100")  # TP = 102
    events = evaluate_positions(provider_with_last("102.5"), [p], NOW)
    assert len(events) == 1
    ev = events[0]
    assert ev.kind == KIND_TP and ev.level == "info"
    assert "حد سود" in ev.title and "BTC-USDT" in ev.title
    assert ev.value == "102.5"
    assert p.status == POS_TP_HIT and p.resolved_at == NOW
    assert p.last_value == "102.5" and p.last_error is None


def test_long_sl_hit_creates_warn_event() -> None:
    p = pos(side="long", entry="100")  # SL = 99
    events = evaluate_positions(provider_with_last("98.9"), [p], NOW)
    assert len(events) == 1
    assert events[0].kind == KIND_SL and events[0].level == "warn"
    assert "حد ضرر" in events[0].title
    assert p.status == POS_SL_HIT


def test_short_direction_math() -> None:
    # شورت با ورود ۱۰۰ و TP ۲٪ → TP = 98؛ قیمت ۹۷٫۸ باید TP را فعال کند
    p = pos(side="short", entry="100")
    events = evaluate_positions(provider_with_last("97.8"), [p], NOW)
    assert len(events) == 1 and events[0].kind == KIND_TP
    # SL شورت = 101؛ قیمت 101.2 → SL
    p2 = pos(side="short", entry="100")
    events2 = evaluate_positions(provider_with_last("101.2"), [p2], NOW)
    assert len(events2) == 1 and events2[0].kind == KIND_SL and p2.status == POS_SL_HIT


def test_no_hit_updates_last_value_and_stays_watching() -> None:
    p = pos(side="long", entry="100")
    events = evaluate_positions(provider_with_last("100.5"), [p], NOW)
    assert events == []
    assert p.status == POS_WATCHING and p.last_value == "100.5" and p.last_checked_at == NOW


def test_resolved_positions_are_not_re_evaluated() -> None:
    p = pos(side="long", entry="100")
    p.status = POS_TP_HIT
    events = evaluate_positions(provider_with_last("105"), [p], NOW)
    assert events == []
    assert p.last_checked_at is None  # دیگر بررسی نشد


def test_position_error_recorded_not_raised() -> None:
    # کانال اعلان هرگز نمی‌شکند: نماد نامعتبر → خطا ثبت، بدون استثنا
    p = StrategyPosition(
        symbol="BAD-USDT",
        side="long",
        entry_price=Decimal("100"),
        tp_price=Decimal("102"),
        sl_price=Decimal("99"),
    )
    events = evaluate_positions(make_provider(), [p], NOW)
    assert events == []
    assert p.status == POS_WATCHING and p.last_error is not None and p.last_value is None


# ---------------- ذخیره‌گاه و اجرای کامل ----------------


def test_store_roundtrip_and_delete(tmp_path: Any) -> None:
    store = StrategyPositionStore(tmp_path / "positions.json")
    p = store.add(pos())
    assert store.list_all()[0].tp_price == p.tp_price
    assert store.delete(p.id) is True
    assert store.delete(p.id) is False
    assert store.list_all() == []


def test_run_strategy_monitor_persists_and_streams_events(tmp_path: Any) -> None:
    pos_store = StrategyPositionStore(tmp_path / "positions.json")
    alert_store = AlertStore(tmp_path / "alerts.json")
    pos_store.add(pos(side="long", entry="100"))  # TP = 102
    events = run_strategy_monitor(provider_with_last("103"), pos_store, alert_store, NOW)
    assert len(events) == 1 and events[0].kind == KIND_TP
    saved = pos_store.list_all()[0]
    assert saved.status == POS_TP_HIT
    # رویداد به جریان هشدارهای مرحلهٔ ۶ هم رفته است
    stream = alert_store.list_events()
    assert len(stream) == 1 and stream[0].kind == KIND_TP
    # دور دوم: موقعیت حل‌شده است → رویداد تکراری نه
    assert run_strategy_monitor(provider_with_last("104"), pos_store, alert_store, NOW + 1000) == []


# ---------------- اندپوینت‌ها ----------------


@pytest.fixture()
def api(tmp_path: Any) -> Iterator[TestClient]:
    provider = make_provider()
    app.dependency_overrides[get_provider] = lambda: provider
    app.dependency_overrides[get_strategy_store] = lambda: _tmp_store(tmp_path)
    app.dependency_overrides[get_paper_store] = lambda: _tmp_paper(tmp_path)
    app.dependency_overrides[get_position_store] = lambda: StrategyPositionStore(
        tmp_path / "positions.json"
    )
    app.dependency_overrides[get_alert_store] = lambda: AlertStore(tmp_path / "alerts.json")
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


def _tmp_store(tmp_path: Any) -> Any:
    from app.strategy import StrategyStore

    store = StrategyStore(tmp_path / "strategy.json")
    store.save(StrategyKPIs(Decimal("2"), Decimal("1")))
    return store


def _tmp_paper(tmp_path: Any) -> Any:
    from app.paper.store import PaperStore

    return PaperStore(tmp_path / "paper.json")


def test_execute_paper_registers_monitor_position(api: TestClient) -> None:
    data = api.post(
        "/api/strategy/execute-paper",
        json={"symbol": "BTC-USDT", "interval": "1h", "side": "long", "budgetUsdt": "100"},
    ).json()
    monitor = data["monitor"]
    assert monitor["symbol"] == "BTC-USDT" and monitor["side"] == "long"
    assert monitor["status"] == POS_WATCHING
    entry = Decimal(monitor["entryPrice"])
    assert Decimal(monitor["tpPrice"]) == entry * Decimal("1.02")
    assert Decimal(monitor["slPrice"]) == entry * Decimal("0.99")
    listed = api.get("/api/strategy/monitor").json()
    assert len(listed["positions"]) == 1 and listed["readOnly"] is True


def test_monitor_check_endpoint_triggers_event(api: TestClient) -> None:
    api.post(
        "/api/strategy/execute-paper",
        json={"symbol": "BTC-USDT", "interval": "1h", "side": "long", "budgetUsdt": "100"},
    )
    # تیکر جعلی ۹۶۴۵۰ زیر SLِ ورودِ ~۹۶۴۵۰ نیست؛ برای فعال‌سازی، حد ضرر را بالا می‌بریم
    positions = api.get("/api/strategy/monitor").json()["positions"]
    assert len(positions) == 1
    # موقعیتِ ثبت‌شده را حذف می‌کنیم و موقعیت قطعیِ تست می‌سازیم:
    # ورود ۱۰۰ با SL=100000 در برابر قیمت فعلی ~۹۶۴۵۰ → فوراً SL فعال می‌شود
    api.delete(f"/api/strategy/monitor/{positions[0]['id']}")
    data = api.post("/api/strategy/monitor/check").json()
    assert data["readOnly"] is True and data["triggered"] == 0
    store = app.dependency_overrides[get_position_store]()
    store.add(
        pos(side="long", entry="100", tp="900000", sl="100000")
    )  # SL=100000 > قیمت فعلی 96450 → SL فعال
    data2 = api.post("/api/strategy/monitor/check").json()
    assert data2["triggered"] == 1
    assert data2["events"][0]["kind"] == KIND_SL
    assert len(api.get("/api/strategy/monitor").json()["positions"]) == 1
    assert api.get("/api/strategy/monitor").json()["positions"][0]["status"] == POS_SL_HIT


def test_monitor_delete_endpoint(api: TestClient) -> None:
    api.post(
        "/api/strategy/execute-paper",
        json={"symbol": "BTC-USDT", "interval": "1h", "side": "long", "budgetUsdt": "100"},
    )
    pid = api.get("/api/strategy/monitor").json()["positions"][0]["id"]
    assert api.delete(f"/api/strategy/monitor/{pid}").json()["deleted"] is True
    assert api.delete(f"/api/strategy/monitor/{pid}").status_code == 404
    assert api.get("/api/strategy/monitor").json()["positions"] == []
