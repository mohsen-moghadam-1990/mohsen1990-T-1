from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.client import OkexClient
from app.demo import DemoProvider
from app.derivatives import (
    DEFAULT_LEVERAGES,
    PLATFORM_FACTS,
    analyze_leverage_risk,
    theoretical_liquidation,
)
from app.server import app, get_provider
from tests.fake import T0, H, default_routes, make_client

PUBLIC = "/api/v1/spot/public/"


def realistic_rows(
    n: int = 30, price0: float = 96450.0, spread: float = 0.006
) -> list[dict[str, Any]]:
    """کندل‌های واقعی‌نما حول قیمت ۹۶هزار با دامنهٔ ~۰٫۶٪ (TR متناسب با قیمت)."""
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
    """کلاینت جعلی با ۳۰ کندل واقعی‌نما (ATR14 به حداقل ۱۵ کندل نیاز دارد)."""
    client_routes = default_routes()
    client_routes[PUBLIC + "candles"] = {"res": realistic_rows()}
    if routes:
        client_routes.update(routes)
    client, _transport = make_client(routes=client_routes)
    return client


# ---------------- فرمول نظری ----------------


def test_theoretical_liquidation_long_short():
    entry = Decimal("100")
    assert theoretical_liquidation(entry, "long", 10) == Decimal("90.0")
    assert theoretical_liquidation(entry, "short", 10) == Decimal("110.0")
    # اهرم ۱۵۰ → حرکت ۰٫۶۶۷٪
    liq = theoretical_liquidation(Decimal("100000"), "long", 150)
    assert abs(float(liq) - 100000 * (1 - 1 / 150)) < 0.01
    # اهرم ۱ بدون فاصله — با یک حرکت قیمتی لیکویید می‌شود
    assert theoretical_liquidation(Decimal("100"), "long", 1) == Decimal("0")


def test_theoretical_liquidation_invalid():
    with pytest.raises(ValueError):
        theoretical_liquidation(Decimal("100"), "up", 10)
    with pytest.raises(ValueError):
        theoretical_liquidation(Decimal("100"), "long", 0)
    # سقف اهرم در سطح تحلیلگر چک می‌شود:
    with pytest.raises(ValueError):
        analyze_leverage_risk(make_provider(), "BTC-USDT", "long", 300)


# ---------------- تحلیلگر ----------------


def test_analyze_leverage_risk_long_default_entry():
    provider = make_provider()
    out = analyze_leverage_risk(provider, "BTC-USDT", "long", 10)
    assert out["symbol"] == "BTC-USDT"
    assert Decimal(out["entryPrice"]) == Decimal("96450.5")  # آخرین قیمت واقعی سیم
    liq = Decimal(out["liquidationPriceTheoretical"])
    expected = Decimal("96450.5") * (1 - Decimal(1) / Decimal(10))
    assert abs(liq - expected) < Decimal("0.001")
    assert out["liquidationDistancePct"] == pytest.approx(10.0, abs=0.01)
    assert out["atr14"] is not None
    assert out["liqDistanceToAtr"] is not None
    assert out["read_only"] is True
    assert out["facts"] == PLATFORM_FACTS
    assert "توصیهٔ معاملاتی نیست" in out["disclaimer"]
    assert "غیرفعال" in out["disclaimer"]


def test_analyze_leverage_risk_short_custom_entry():
    provider = make_provider()
    out = analyze_leverage_risk(provider, "btcusdt", "short", 25, entry_price="100000")
    assert out["symbol"] == "BTC-USDT"
    liq = Decimal(out["liquidationPriceTheoretical"])
    expected = Decimal("100000") * (1 + Decimal(1) / Decimal(25))
    assert abs(liq - expected) < Decimal("0.001")
    assert out["liquidationDistancePct"] == pytest.approx(4.0, abs=0.01)


def test_risk_class_scales_with_leverage():
    provider = make_provider()
    low = analyze_leverage_risk(provider, "BTC-USDT", "long", 2)
    high = analyze_leverage_risk(provider, "BTC-USDT", "long", 150)
    # اهرم ۲ → فاصلهٔ لیکویید ۵۰٪ → ریسک کم
    # اهرم ۱۵۰ → فاصلهٔ ۰٫۶۷٪ → ریسک بحرانی/بسیار بالا
    assert high["riskClass"] in ("بحرانی", "بسیار بالا")
    assert low["liqDistanceToAtr"] > high["liqDistanceToAtr"]
    assert low["riskClass"] == "کم"


def test_invalid_inputs():
    provider = make_provider()
    with pytest.raises(ValueError):
        analyze_leverage_risk(provider, "BTC-USDT", "up", 10)
    with pytest.raises(ValueError):
        analyze_leverage_risk(provider, "BTC-USDT", "long", 500)
    # نماد ناموجود در سیم → خطای نماد نامعتبر صرافی (کد ۱۱۸)
    from app.common import OkexError

    with pytest.raises(OkexError):
        analyze_leverage_risk(provider, "BAD-USDT", "long", 10)


def test_platform_facts_are_verified_only():
    assert PLATFORM_FACTS["apiEndpointsDocumented"] is False
    assert PLATFORM_FACTS["apiOrderPlacement"] == "disabled"
    assert PLATFORM_FACTS["maxLeverageClaimed"] == 150
    assert len(PLATFORM_FACTS["sources"]) >= 3
    assert "هرگز سفارش تعهدی نمی‌سازد" in str(PLATFORM_FACTS["note"])
    assert 150 in DEFAULT_LEVERAGES


def test_derivatives_never_sends_non_public_requests():
    client, transport = make_client()
    analyze_leverage_risk(client, "BTC-USDT", "long", 10)
    for request in transport.requests:
        assert request.method == "GET"
        assert request.url.path.startswith(PUBLIC)


# ---------------- اندپوینت‌ها ----------------


@pytest.fixture()
def api():
    provider = make_provider()
    app.dependency_overrides[get_provider] = lambda: provider
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


def test_derivatives_status_endpoint(api):
    body = api.get("/api/derivatives/status").json()
    assert body["apiEndpointsDocumented"] is False
    assert body["apiOrderPlacement"] == "disabled"
    assert body["marketExists"] is True


def test_derivatives_risk_endpoint(api):
    r = api.get("/api/derivatives/risk/BTC-USDT?side=long&leverage=10")
    assert r.status_code == 200
    data = r.json()
    assert data["symbol"] == "BTC-USDT"
    assert data["read_only"] is True
    assert data["liquidationDistancePct"] == pytest.approx(10.0, abs=0.01)


def test_derivatives_risk_validation(api):
    assert api.get("/api/derivatives/risk/BTC-USDT?side=up&leverage=10").status_code == 400
    assert api.get("/api/derivatives/risk/BTC-USDT?side=long&leverage=500").status_code == 422
    assert (
        api.get("/api/derivatives/risk/BTC-USDT?side=long&leverage=10&interval=2h").status_code
        == 400
    )
    assert api.get("/api/derivatives/risk/ZZZ-USDT?side=long&leverage=10").status_code in (400, 502)


def test_demo_provider_also_works():
    provider = DemoProvider(now_ms=1_733_374_800_000)
    out = analyze_leverage_risk(provider, "BTC-USDT", "long", 10)
    assert out["symbol"] == "BTC-USDT"
    assert out["read_only"] is True
