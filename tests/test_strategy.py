"""آزمون‌های دستیار استراتژی — گیت دو KPI + پیشنهاد + اجرای شبیه‌سازی (آفلاین)."""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.client import OkexClient
from app.paper.store import PaperStore
from app.server import app, get_paper_store, get_provider, get_strategy_store
from app.strategy import (
    StrategyKPIs,
    StrategyStore,
    build_proposal,
    new_kpis,
    paper_entry_qty,
)
from tests.fake import T0, H, default_routes, make_client

PUBLIC = "/api/v1/spot/public/"
TICKER_LAST = Decimal("96450.5")


def realistic_rows(
    n: int = 60, price0: float = 96450.0, spread: float = 0.006, step: float = 10.0
) -> list[dict[str, Any]]:
    """کندل‌های واقعی‌نما — ترتیب قدیم→جدید (صعودی با step>0، نزولی با step<0)."""
    rows: list[dict[str, Any]] = []
    for i in range(n):
        price = price0 + step * i
        rows.append(
            {
                "time": T0 - (n - 1 - i) * H,
                "open": str(price),
                "high": str(price * (1 + spread / 2)),
                "low": str(price * (1 - spread / 2)),
                "close": str(price),
                "volume": "1",
            }
        )
    return rows


def make_provider(routes: dict[str, Any] | None = None, step: float = 10.0) -> OkexClient:
    client_routes = default_routes()
    client_routes[PUBLIC + "candles"] = {"res": realistic_rows(step=step)}
    if routes:
        client_routes.update(routes)
    client, _transport = make_client(routes=client_routes)
    return client


# ---------------- اعتبارسنجی KPI ----------------


def test_new_kpis_valid() -> None:
    kpis = new_kpis("2.5", "1")
    assert kpis.target_profit_pct == Decimal("2.5")
    assert kpis.max_loss_pct == Decimal("1")
    assert kpis.to_dict() == {"targetProfitPct": "2.5", "maxLossPct": "1"}
    assert StrategyKPIs.from_dict(kpis.to_dict()) == kpis


@pytest.mark.parametrize(
    ("tp", "sl"), [("0", "1"), ("-1", "1"), ("0.05", "1"), ("150", "1"), ("2", "abc"), ("abc", "1")]
)
def test_new_kpis_invalid(tp: str, sl: str) -> None:
    with pytest.raises(ValueError):
        new_kpis(tp, sl)


# ---------------- ذخیره‌گاه ----------------


def test_store_roundtrip_and_clear(tmp_path: Any) -> None:
    store = StrategyStore(tmp_path / "strategy.json")
    assert store.get() is None
    store.save(new_kpis("2.5", "1"))
    assert store.get() == new_kpis("2.5", "1")
    assert store.clear() is True
    assert store.get() is None
    assert store.clear() is False


# ---------------- پیشنهاد ----------------


def test_proposal_long_math_and_plan() -> None:
    kpis = new_kpis("2", "1")
    p = build_proposal(make_provider(), "BTC-USDT", "1h", kpis, "long")
    assert p["side"] == "long" and p["symbol"] == "BTC-USDT" and p["interval"] == "1h"
    entry = Decimal(p["entryPrice"])
    assert Decimal(p["tpPrice"]) == entry * Decimal("1.02")
    assert Decimal(p["slPrice"]) == entry * Decimal("0.99")
    assert p["rewardRiskRatio"] == 2.0
    assert p["guardOrderPlan"]["stopTypePaper"] == "STOP_LIMIT"
    assert p["guardOrderPlan"]["stopTypeLive"] == "STOP_LOSS_LIMIT"
    assert Decimal(p["guardOrderPlan"]["stopPrice"]) == Decimal(p["slPrice"])
    assert p["readOnly"] is True and p["confirmWordRequired"] == "تایید"
    assert p["atr14"] is not None and p["atrPct"] is not None


def test_proposal_short_math() -> None:
    kpis = new_kpis("3", "2")
    p = build_proposal(make_provider(), "BTC-USDT", "1h", kpis, "short")
    entry = Decimal(p["entryPrice"])
    assert Decimal(p["tpPrice"]) == entry * Decimal("0.97")
    assert Decimal(p["slPrice"]) == entry * Decimal("1.02")
    assert any("شورت" in w for w in p["warnings"])


def test_proposal_auto_side_is_transparent() -> None:
    p = build_proposal(make_provider(), "BTC-USDT", "1h", new_kpis("2", "1"))
    assert p["sideAuto"] in ("long", "short")
    assert p["trendNote"]
    # کندل‌ها صعودی‌اند (step=10) → جهت خودکار long
    assert p["sideAuto"] == "long"
    p_down = build_proposal(make_provider(step=-10), "BTC-USDT", "1h", new_kpis("2", "1"))
    assert p_down["sideAuto"] == "short"


def test_proposal_tight_sl_warning() -> None:
    # حد ضرر بسیار تنگ (۰٫۱٪) در برابر نوسان ~۰٫۷٪ → هشدار خروج زودهنگام
    p = build_proposal(make_provider(), "BTC-USDT", "1h", new_kpis("2", "0.1"), "long")
    assert any("زودهنگام" in w for w in p["warnings"])


def test_proposal_bad_reward_ratio_warning() -> None:
    p = build_proposal(make_provider(), "BTC-USDT", "1h", new_kpis("0.5", "2"), "long")
    assert any("پاداش کمتر از ریسک" in w for w in p["warnings"])


def test_proposal_with_budget_suggests_qty() -> None:
    p = build_proposal(
        make_provider(), "BTC-USDT", "1h", new_kpis("2", "1"), "long", Decimal("500")
    )
    entry = Decimal(p["entryPrice"])
    # مقدار به تیک واقعی جفت (0.0001 از اندپوینت عمومی pairs) به پایین رُند شده
    qty_raw = Decimal("500") / entry
    expected = (qty_raw / Decimal("0.0001")).to_integral_value(rounding="ROUND_FLOOR") * Decimal(
        "0.0001"
    )
    assert Decimal(p["suggestedQty"]) == expected
    assert Decimal(p["suggestedQty"]) <= qty_raw
    assert p["quantityTick"] == "0.0001"
    with pytest.raises(ValueError):
        build_proposal(make_provider(), "BTC-USDT", "1h", new_kpis("2", "1"), "long", Decimal("0"))


def test_proposal_invalid_side() -> None:
    with pytest.raises(ValueError):
        build_proposal(make_provider(), "BTC-USDT", "1h", new_kpis("2", "1"), "up")


def test_paper_entry_qty_from_budget_or_account(tmp_path: Any) -> None:
    from app.paper.engine import PaperEngine
    from app.paper.store import PaperStore

    provider = make_provider()
    engine = PaperEngine(provider, PaperStore(tmp_path / "paper.json"))
    proposal = build_proposal(provider, "BTC-USDT", "1h", new_kpis("2", "1"), "long")
    qty = paper_entry_qty(engine, proposal, Decimal("100"))
    assert qty == (Decimal("100") / Decimal(proposal["entryPrice"])).quantize(Decimal("0.000001"))
    # بدون بودجه → ۱۰٪ موجودی مجازی پیش‌فرض (۱۰۰۰ → ۱۰۰ USDT)
    qty_auto = paper_entry_qty(engine, proposal, None)
    assert qty_auto == (Decimal("100") / Decimal(proposal["entryPrice"])).quantize(
        Decimal("0.000001")
    )


# ---------------- اندپوینت‌ها ----------------


@pytest.fixture()
def api(tmp_path: Any) -> Iterator[TestClient]:
    store = StrategyStore(tmp_path / "strategy.json")
    provider = make_provider()
    paper_store = PaperStore(tmp_path / "paper.json")
    app.dependency_overrides[get_strategy_store] = lambda: store
    app.dependency_overrides[get_provider] = lambda: provider
    app.dependency_overrides[get_paper_store] = lambda: paper_store
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


def test_kpi_gate_flow(api: TestClient) -> None:
    # ۱) صفحهٔ اول: هنوز onboarded نیست
    status = api.get("/api/strategy").json()
    assert status["onboarded"] is False and status["kpis"] is None
    # ۲) پیشنهاد بدون KPI → ۴۰۰ با پیام گیت
    assert api.post("/api/strategy/proposal", json={"symbol": "BTC-USDT"}).status_code == 400
    # ۳) ذخیرهٔ هر دو KPI
    saved = api.post(
        "/api/strategy/kpis", json={"targetProfitPct": "2.5", "maxLossPct": "1"}
    ).json()
    assert saved["onboarded"] is True and saved["kpis"]["targetProfitPct"] == "2.5"
    assert api.get("/api/strategy").json()["onboarded"] is True
    # ۴) مقدار نامعتبر → ۴۰۰
    assert (
        api.post(
            "/api/strategy/kpis", json={"targetProfitPct": "-1", "maxLossPct": "1"}
        ).status_code
        == 400
    )
    # ۵) بازنشانی → گیت دوباره
    assert api.delete("/api/strategy/kpis").json()["cleared"] is True
    assert api.get("/api/strategy").json()["onboarded"] is False


def test_proposal_endpoint(api: TestClient) -> None:
    api.post("/api/strategy/kpis", json={"targetProfitPct": "2", "maxLossPct": "1"})
    p = api.post(
        "/api/strategy/proposal", json={"symbol": "BTC-USDT", "interval": "1h", "side": "long"}
    ).json()
    assert p["side"] == "long" and p["targetProfitPct"] == 2.0 and p["maxLossPct"] == 1.0
    assert p["readOnly"] is True and p["confirmWordRequired"] == "تایید"
    assert (
        api.post(
            "/api/strategy/proposal", json={"symbol": "BTC-USDT", "interval": "9m"}
        ).status_code
        == 400
    )
    assert api.post("/api/strategy/proposal", json={"symbol": "BAD-USDT"}).status_code == 502


def test_execute_paper_endpoint(api: TestClient) -> None:
    api.post("/api/strategy/kpis", json={"targetProfitPct": "2", "maxLossPct": "1"})
    data = api.post(
        "/api/strategy/execute-paper",
        json={"symbol": "BTC-USDT", "interval": "1h", "side": "long", "budgetUsdt": "100"},
    ).json()
    order = data["order"]
    assert order["side"] == "buy" and order["symbol"] == "BTC-USDT"
    assert order["status"] == "FILLED" and order["fills"]
    # مقدار به تیک واقعی جفت (0.001) رُند شده → نهional ≤ بودجه ولی نزدیک آن
    assert Decimal("90") <= Decimal(order["fills"][0]["notional"]) <= Decimal("100")
    assert "تایید" in data["proposal"]["confirmWordRequired"]
    # حساب شبیه‌سازی باید حدود بودجه خرج کرده باشد
    account = api.get("/api/paper/account", params={"refresh": "true"}).json()
    free_usdt = Decimal(str(account["balances"]["USDT"]["free"]))
    assert Decimal("898") < free_usdt <= Decimal("910")
