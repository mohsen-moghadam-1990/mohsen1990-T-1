"""آزمون‌های هشدارها و پایش بازار — کاملاً آفلاین؛ هیچ سفارشی ساخته نمی‌شود."""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.alerts import (
    ALERT_KINDS,
    AlertEvent,
    AlertStore,
    evaluate_rules,
    new_alert_rule,
    run_alert_check,
)
from app.client import OkexClient
from app.config import load_settings
from app.server import app, get_alert_store, get_provider
from tests.fake import T0, H, default_routes, make_client

PUBLIC = "/api/v1/spot/public/"
NOW_MS = 1_700_000_000_000


def realistic_rows(
    n: int = 30, price0: float = 96450.0, spread: float = 0.006
) -> list[dict[str, Any]]:
    """کندل‌های واقعی‌نما حول قیمت ۹۶هزار (برای ATR14 قاعدهٔ لیکویید)."""
    rows: list[dict[str, Any]] = []
    for i in range(n):
        price = price0 - i * 10
        rows.append(
            {
                "time": T0 - i * H,
                "open": str(price),
                "high": str(price * (1 + spread / 2)),
                "low": str(price * (1 - spread / 2)),
                "close": str(price),
                "volume": "1",
            }
        )
    return rows


def make_provider(routes: dict[str, Any] | None = None) -> OkexClient:
    client_routes = default_routes()
    client_routes[PUBLIC + "candles"] = {"res": realistic_rows()}
    if routes:
        client_routes.update(routes)
    client, _transport = make_client(routes=client_routes)
    return client


def make_store(tmp_path: Any) -> AlertStore:
    return AlertStore(tmp_path / "alerts.json")


# ---------------- ساخت قاعده ----------------


def test_new_alert_rule_defaults_and_label() -> None:
    rule = new_alert_rule("btc-usdt", "price_above", "100000")
    assert rule.symbol == "BTC-USDT"
    assert rule.threshold == Decimal("100000")
    assert rule.enabled and rule.one_shot
    assert rule.kind in ALERT_KINDS
    assert rule.to_dict()["kindLabelFa"]


@pytest.mark.parametrize(
    ("kind", "threshold"),
    [
        ("nope", "100"),
        ("price_above", "-1"),
        ("price_above", "0"),
        ("price_above", "abc"),
        ("liq_distance_below", "-2"),
    ],
)
def test_new_alert_rule_invalid_inputs(kind: str, threshold: str) -> None:
    with pytest.raises(ValueError):
        new_alert_rule("BTC-USDT", kind, threshold)


def test_new_alert_rule_liq_validation() -> None:
    with pytest.raises(ValueError):
        new_alert_rule("BTC-USDT", "liq_distance_below", "3", side="up")
    with pytest.raises(ValueError):
        new_alert_rule("BTC-USDT", "liq_distance_below", "3", leverage=500)
    with pytest.raises(ValueError):
        new_alert_rule("BTC-USDT", "liq_distance_below", "3", interval="9m")
    rule = new_alert_rule("BTC-USDT", "liq_distance_below", "3", side="short", leverage=150)
    assert rule.leverage == 150 and rule.side == "short"


# ---------------- ارزیابی قواعد ----------------


def test_price_above_triggers_and_one_shot_disables() -> None:
    rule = new_alert_rule("BTC-USDT", "price_above", "90000")
    events, updated = evaluate_rules(make_provider(), [rule], NOW_MS)
    assert len(events) == 1
    assert events[0].rule_id == rule.id
    assert events[0].level == "info"
    assert "BTC-USDT" in events[0].title
    assert updated[0].enabled is False  # one-shot
    assert updated[0].last_value == "96450.5"
    assert updated[0].last_triggered_at == NOW_MS


def test_price_below_not_triggered_when_above() -> None:
    rule = new_alert_rule("BTC-USDT", "price_below", "1000")
    events, updated = evaluate_rules(make_provider(), [rule], NOW_MS)
    assert events == []
    assert updated[0].enabled is True
    assert updated[0].last_error is None


def test_change_pct_above_triggers() -> None:
    # تیکر جعلی: priceChangePercent=2.39
    rule = new_alert_rule("BTC-USDT", "change_pct_above", "2")
    events, _ = evaluate_rules(make_provider(), [rule], NOW_MS)
    assert len(events) == 1
    assert "۲۴ساعته" in events[0].title


def test_liq_distance_triggers_with_warn_level() -> None:
    # لانگ ۵۰x → فاصلهٔ لیکویید ۲٪ ≤ آستانهٔ ۳٪
    rule = new_alert_rule("BTC-USDT", "liq_distance_below", "3", side="long", leverage=50)
    events, updated = evaluate_rules(make_provider(), [rule], NOW_MS)
    assert len(events) == 1
    assert events[0].level == "warn"
    assert "لیکویید" in events[0].title
    assert updated[0].last_value == "2"


def test_liq_distance_error_level_under_1pct() -> None:
    rule = new_alert_rule("BTC-USDT", "liq_distance_below", "3", side="short", leverage=150)
    events, _ = evaluate_rules(make_provider(), [rule], NOW_MS)
    assert len(events) == 1
    assert events[0].level == "error"  # فاصلهٔ ۰٫۶۷٪ ≤ ۱٪


def test_dedupe_window_prevents_repeat() -> None:
    # پنجرهٔ حذف تکرار الگوی واقعی: ۳۰۰ ثانیه
    rule = new_alert_rule("BTC-USDT", "change_pct_above", "2", one_shot=False)
    provider = make_provider()
    first, _ = evaluate_rules(provider, [rule], NOW_MS)
    second, _ = evaluate_rules(provider, [rule], NOW_MS + 60_000)
    third, _ = evaluate_rules(provider, [rule], NOW_MS + 301_000)
    assert len(first) == 1
    assert second == []
    assert len(third) == 1  # بعد از پنجرهٔ ۵ دقیقه‌ای دوباره هشدار می‌دهد


def test_disabled_rule_is_skipped() -> None:
    rule = new_alert_rule("BTC-USDT", "price_above", "1")
    rule.enabled = False
    events, updated = evaluate_rules(make_provider(), [rule], NOW_MS)
    assert events == []
    assert updated[0].last_checked_at is None  # قاعدهٔ غیرفعال بررسی نمی‌شود


def test_rule_error_is_recorded_not_raised() -> None:
    # کانال اعلان هرگز نمی‌شکند: نماد نامعتبر → خطا ثبت می‌شود، نه استثنا
    rule = new_alert_rule("BAD-USDT", "price_above", "1")
    events, updated = evaluate_rules(make_provider(), [rule], NOW_MS)
    assert events == []
    assert updated[0].last_error is not None
    assert updated[0].last_value is None


# ---------------- ذخیره‌گاه ----------------


def test_store_roundtrip(tmp_path: Any) -> None:
    store = make_store(tmp_path)
    rule = new_alert_rule("BTC-USDT", "price_above", "100")
    store.add_rule(rule)
    assert store.list_rules()[0].symbol == "BTC-USDT"
    rule.enabled = False
    store.update_rule(rule)
    assert store.list_rules()[0].enabled is False
    event = AlertEvent(
        id="e1",
        rule_id=rule.id,
        symbol="BTC-USDT",
        kind="price_above",
        level="info",
        title="t",
        body="b",
        value="100",
        ts=NOW_MS,
    )
    store.commit(store.list_rules(), [event])
    assert store.list_events()[0].title == "t"
    assert store.delete_rule(rule.id) is True
    assert store.delete_rule(rule.id) is False
    assert store.list_rules() == []


def test_store_events_capped_at_200(tmp_path: Any) -> None:
    store = make_store(tmp_path)
    for batch in range(4):
        events = [
            AlertEvent(
                id=f"e{batch}-{i}",
                rule_id="r",
                symbol="BTC-USDT",
                kind="price_above",
                level="info",
                title=f"t{i}",
                body="b",
                value="1",
                ts=NOW_MS + batch * 100 + i,
            )
            for i in range(70)
        ]
        store.commit([], events)
    assert len(store.list_events()) == 200
    assert store.list_events()[-1].id == "e3-69"  # قدیمی‌ها حذف، تازه‌ها مانده‌اند


def test_run_alert_check_persists_state(tmp_path: Any) -> None:
    store = make_store(tmp_path)
    store.add_rule(new_alert_rule("BTC-USDT", "price_above", "90000", one_shot=True))
    provider = make_provider()
    first = run_alert_check(provider, store, NOW_MS)
    second = run_alert_check(provider, store, NOW_MS + 1000)
    assert len(first) == 1
    assert second == []  # one-shot غیرفعال شده
    saved = store.list_rules()[0]
    assert saved.enabled is False and saved.last_value == "96450.5"


# ---------------- اندپوینت‌ها ----------------


@pytest.fixture()
def api(tmp_path: Any) -> Iterator[TestClient]:
    store = make_store(tmp_path)
    provider = make_provider()
    app.dependency_overrides[get_alert_store] = lambda: store
    app.dependency_overrides[get_provider] = lambda: provider
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


def test_api_alerts_create_list_toggle_delete(api: TestClient) -> None:
    resp = api.post(
        "/api/alerts", json={"symbol": "BTC-USDT", "kind": "price_above", "threshold": "100000"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["readOnly"] is True
    rule = body["rule"]
    assert rule["symbol"] == "BTC-USDT" and rule["enabled"] is True

    listed = api.get("/api/alerts").json()
    assert len(listed["rules"]) == 1
    assert listed["readOnly"] is True
    assert "قیمت بالای آستانه برود" in listed["kinds"]["price_above"]

    toggled = api.patch(f"/api/alerts/{rule['id']}?enabled=false")
    assert toggled.json()["rule"]["enabled"] is False

    deleted = api.delete(f"/api/alerts/{rule['id']}")
    assert deleted.json()["deleted"] is True
    assert api.get("/api/alerts").json()["rules"] == []
    assert api.patch(f"/api/alerts/{rule['id']}?enabled=true").status_code == 404
    assert api.delete(f"/api/alerts/{rule['id']}").status_code == 404


def test_api_alerts_create_invalid_returns_400(api: TestClient) -> None:
    resp = api.post("/api/alerts", json={"symbol": "BTC-USDT", "kind": "nope", "threshold": "1"})
    assert resp.status_code == 400
    resp = api.post(
        "/api/alerts", json={"symbol": "BTC-USDT", "kind": "price_above", "threshold": "-5"}
    )
    assert resp.status_code == 400


def test_api_alerts_check_triggers(api: TestClient) -> None:
    api.post(
        "/api/alerts", json={"symbol": "BTC-USDT", "kind": "change_pct_above", "threshold": "2"}
    )
    data = api.post("/api/alerts/check").json()
    assert data["readOnly"] is True
    assert data["triggered"] == 1
    assert data["events"][0]["kind"] == "change_pct_above"
    # one-shot غیرفعال شد؛ دور دوم چیزی نمی‌دهد
    assert api.post("/api/alerts/check").json()["triggered"] == 0


def test_settings_alert_interval() -> None:
    import os

    original = os.environ.get("OKEX_ALERT_INTERVAL_SECONDS")
    try:
        os.environ["OKEX_ALERT_INTERVAL_SECONDS"] = "45"
        assert load_settings().alert_interval_seconds == 45.0
        os.environ["OKEX_ALERT_INTERVAL_SECONDS"] = "0"
        assert load_settings().alert_interval_seconds == 0.0  # غیرفعال
        os.environ["OKEX_ALERT_INTERVAL_SECONDS"] = "3"  # زیر حداقل ۱۰ → پیش‌فرض
        assert load_settings().alert_interval_seconds == 30.0
    finally:
        if original is None:
            os.environ.pop("OKEX_ALERT_INTERVAL_SECONDS", None)
        else:
            os.environ["OKEX_ALERT_INTERVAL_SECONDS"] = original
