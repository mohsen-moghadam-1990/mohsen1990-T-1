"""سرور وب فقط‌خواندنی برای نمایش و تحلیل اولیهٔ بازار اوکی‌اکسچنج.

- هیچ کلید API در این سرویس وجود ندارد؛ همهٔ داده‌ها از اندپوینت‌های عمومی می‌آید.
- با متغیر محیطی OKEX_DEMO=1 دادهٔ ساختگی (حالت نمایشی) سرو می‌شود — فقط برای پیش‌نمایش UI.
- پیکربندی از app/config.py خوانده می‌شود (متغیرهای محیطی؛ شیوهٔ ۱۲فاکتور).
- اجرا:  uvicorn app.server:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict

from . import __version__
from .agents.pipeline import run_deep_analysis
from .alerts import (
    ALERT_KIND_LABELS_FA,
    AlertStore,
    new_alert_rule,
    run_alert_check,
)
from .analysis import summarize
from .auth import (
    MIN_PASSWORD_LEN,
    SESSION_COOKIE,
    SESSION_TTL_MS,
    AuthStore,
    LoginRateLimiter,
    make_session_token,
    new_totp_secret,
    otpauth_uri,
    resolve_password_from_env,
    verify_password,
    verify_session_token,
    verify_totp,
)
from .client import INTERVALS, OkexClient
from .common import InvalidSymbolError, OkexError, normalize_symbol
from .config import get_settings
from .demo import DemoProvider
from .derivatives import PLATFORM_FACTS, analyze_leverage_risk
from .keys import KEY_EXCHANGE_API, KEY_EXCHANGE_SECRET, KEY_LLM, RuntimeKeyStore
from .live import CONFIRM_WORD, LiveOrderRejected, LiveOrderService
from .llm.client import LLMClient, LLMError, MockLLMClient, OpenAICompatibleClient
from .models import Candle, OrderBook, Pair, Ticker, Trade
from .monitor import StrategyPosition, StrategyPositionStore, run_strategy_monitor
from .paper.engine import PaperEngine
from .paper.models import PaperOrderRejected
from .paper.store import PaperStore
from .strategy import (
    StrategyStore,
    build_proposal,
    new_kpis,
    paper_entry_qty,
    tp_sl_prices,
)
from .trade import OkexTradeClient, TradeError

STATIC_DIR = Path(__file__).resolve().parent / "static"


class MarketProvider(Protocol):
    """رابط منبع دادهٔ بازار — OkexClient (واقعی) یا DemoProvider (ساختگی) هر دو این را برآورده می‌کنند."""

    base_url: str
    demo: bool

    def pairs(self) -> list[Pair]: ...
    def tickers(self) -> list[Ticker]: ...
    def ticker(self, symbol: str) -> Ticker: ...
    def order_book(self, symbol: str, limit: int) -> OrderBook: ...
    def recent_trades(self, symbol: str, limit: int) -> list[Trade]: ...
    def candles(self, symbol: str, interval: str, limit: int) -> list[Candle]: ...


@lru_cache(maxsize=1)
def get_provider() -> MarketProvider:
    """انتخاب منبع داده بر اساس تنظیمات (حالت نمایشی یا کلاینت واقعی فقط‌خواندنی)."""
    settings = get_settings()
    if settings.demo:
        return DemoProvider()
    return OkexClient(
        base_url=settings.base_url,
        timeout=settings.timeout_seconds,
        min_request_interval=settings.min_request_interval,
    )


@lru_cache(maxsize=1)
def get_paper_store() -> PaperStore:
    """ذخیره‌گاه وضعیت شبیه‌سازی (فایل محلی؛ مسیر از تنظیمات)."""
    return PaperStore(get_settings().paper_state_path)


@lru_cache(maxsize=1)
def get_alert_store() -> AlertStore:
    """ذخیره‌گاه هشدارهای محلی (فایل gitignore-شدهٔ data/alerts.json؛ مسیر از تنظیمات)."""
    return AlertStore(get_settings().alerts_path)


@lru_cache(maxsize=1)
def get_strategy_store() -> StrategyStore:
    """ذخیره‌گاه KPIهای استراتژی کاربر (فایل gitignore-شدهٔ data/strategy.json)."""
    return StrategyStore(get_settings().strategy_path)


@lru_cache(maxsize=1)
def get_position_store() -> StrategyPositionStore:
    """ذخیره‌گاه موقعیت‌های استراتژی تحت پایش (فایل gitignore-شدهٔ data/strategy_positions.json)."""
    return StrategyPositionStore(get_settings().strategy_positions_path)


@lru_cache(maxsize=1)
def get_auth_store() -> AuthStore:
    """ذخیره‌گاه پیکربندی ورود داشبورد (فایل gitignore-شده؛ مسیر از تنظیمات)."""
    return AuthStore(get_settings().dashboard_auth_path)


login_rate_limiter = LoginRateLimiter()


def _dashboard_auth_enabled() -> bool:
    """احراز فعال است اگر رمز از محیط یا فایل تنظیم شده باشد؛ وگرنه حالت راه‌اندازی (باز)."""
    if resolve_password_from_env():
        return True
    record = get_auth_store().load()
    return bool(record and record.get("password"))


def _request_session_token(request: Request) -> str | None:
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie:
        return cookie
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        return header[7:].strip() or None
    return None


def _session_valid(request: Request) -> bool:
    token = _request_session_token(request)
    if not token:
        return False
    secret = get_auth_store().session_secret()
    return verify_session_token(secret, token, int(time.time() * 1000))


def get_paper_engine(
    provider: MarketProvider = Depends(get_provider),
    store: PaperStore = Depends(get_paper_store),
) -> PaperEngine:
    """موتور شبیه‌سازی: فقط از دادهٔ عمومی بازار استفاده می‌کند؛ هیچ سفارش واقعی نمی‌زند."""
    settings = get_settings()
    return PaperEngine(
        provider,
        store,
        fee_pct=settings.paper_fee_pct,
        start_usdt=settings.paper_start_usdt,
        start_irt=settings.paper_start_irt,
    )


def get_trade_client(provider: MarketProvider = Depends(get_provider)) -> OkexTradeClient | None:
    """کلاینت معاملهٔ واقعی — فقط وقتی کلید/رمز صرافی از محیط یا فایل زمان اجرا موجود باشد."""
    if provider.demo:
        return None  # حالت نمایشی: هیچ کلاینت معامله‌ای ساخته نمی‌شود
    keys = get_runtime_keys()
    api_key, _ = keys.resolve(KEY_EXCHANGE_API)
    api_secret, _ = keys.resolve(KEY_EXCHANGE_SECRET)
    if not api_key or not api_secret:
        return None
    return OkexTradeClient(
        api_key=api_key,
        api_secret=api_secret,
        base_url=get_settings().base_url,
        timeout=get_settings().timeout_seconds,
    )


def get_live_service(
    provider: MarketProvider = Depends(get_provider),
    trade: OkexTradeClient | None = Depends(get_trade_client),
) -> LiveOrderService | None:
    """سرویس معاملهٔ واقعی با تأیید دستی — در حالت نمایشی یا بدون کلید، None."""
    if trade is None or provider.demo:
        return None
    return LiveOrderService(trade, provider, get_settings().live_audit_path)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """چرخهٔ حیات سرور — حلقهٔ پایش هشدارها را در پس‌زمینه اجرا و در پایان قطع می‌کند.

    پایش هشدار فقط GET عمومی می‌زند و هیچ سفارشی نمی‌سازد؛ دورهٔ آن با
    OKEX_ALERT_INTERVAL_SECONDS تنظیم می‌شود (۰ = غیرفعال).
    """
    watcher = asyncio.create_task(_alert_watch_loop())
    yield
    watcher.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await watcher


def _alert_watch_provider() -> MarketProvider:
    """منبع دادهٔ حلقهٔ پس‌زمینه — بدون Depends؛ همان منطق get_provider."""
    settings = get_settings()
    if settings.demo:
        return DemoProvider()
    return OkexClient(
        base_url=settings.base_url,
        timeout=settings.timeout_seconds,
        min_request_interval=settings.min_request_interval,
    )


async def _alert_watch_loop() -> None:
    """حلقهٔ پس‌زمینه — هشدارها و پایش استراتژی؛ خطاها فقط نادیده می‌شوند (هرگز سفارش)."""
    while True:
        interval = get_settings().alert_interval_seconds
        await asyncio.sleep(interval if interval > 0 else 30.0)
        if interval <= 0:
            continue
        provider = _alert_watch_provider()
        with contextlib.suppress(Exception):
            run_alert_check(provider, get_alert_store())
        with contextlib.suppress(Exception):
            run_strategy_monitor(provider, get_position_store(), get_alert_store())


app = FastAPI(title="OK-EX Market Viewer (read-only)", version=__version__, lifespan=lifespan)


@app.middleware("http")
async def dashboard_auth_guard(request: Request, call_next: Any) -> Any:
    """قفل داشبورد روی مسیرهای شخصی/خطرناک — دادهٔ عمومی بازار و /api/auth باز می‌مانند.

    اگر رمز تنظیم نشده باشد (راه‌اندازی اولیه) همه‌چیز باز است و نخستین «ساخت رمز»
    در UI آن را قفل می‌کند؛ برای حالت سخت‌گیرانه OKEX_DASHBOARD_PASSWORD را تنظیم کنید.
    """
    path = request.url.path
    protected = (
        path.startswith("/api/keys")
        or path.startswith("/api/live")
        or path.startswith("/api/paper")
        or path.startswith("/api/alerts")
        or path.startswith("/api/strategy")
    )
    if protected and _dashboard_auth_enabled() and not _session_valid(request):
        return JSONResponse(status_code=401, content={"detail": "برای این بخش باید وارد شوید"})
    return await call_next(request)


@app.exception_handler(OkexError)
async def okex_error_handler(request: Request, exc: OkexError) -> JSONResponse:
    status = 400 if isinstance(exc, InvalidSymbolError) else 502
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(PaperOrderRejected)
async def paper_rejected_handler(request: Request, exc: PaperOrderRejected) -> JSONResponse:
    """سفارش شبیه‌سازی/واقعی نقض شرایط صرافی یا محافظ تأیید کرده است."""
    return JSONResponse(status_code=400, content={"detail": exc.message})


@app.exception_handler(TradeError)
async def trade_error_handler(request: Request, exc: TradeError) -> JSONResponse:
    """خطای مسیر معاملهٔ واقعی (امضا/شبکه/پاسخ صرافی) — پیام صرافی حفظ می‌شود."""
    status = 400 if (exc.http_status or 500) < 500 else 502
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/meta")
def api_meta(provider: MarketProvider = Depends(get_provider)) -> dict[str, Any]:
    return {
        "base_url": provider.base_url,
        "demo": provider.demo,
        "read_only": True,
        "doc": "https://docs.ok-ex.io",
        "version": __version__,
    }


@app.get("/api/pairs")
def api_pairs(provider: MarketProvider = Depends(get_provider)) -> dict[str, Any]:
    return {"pairs": [p.to_dict() for p in provider.pairs()]}


@app.get("/api/tickers")
def api_tickers(provider: MarketProvider = Depends(get_provider)) -> dict[str, Any]:
    rows = sorted(provider.tickers(), key=lambda t: float(t.quote_volume or 0), reverse=True)
    return {"tickers": [t.to_dict() for t in rows]}


@app.get("/api/ticker/{symbol}")
def api_ticker(symbol: str, provider: MarketProvider = Depends(get_provider)) -> dict[str, Any]:
    return provider.ticker(symbol).to_dict()


@app.get("/api/book/{symbol}")
def api_book(
    symbol: str,
    limit: int = Query(20, ge=1, le=100),
    provider: MarketProvider = Depends(get_provider),
) -> dict[str, Any]:
    return provider.order_book(symbol, limit).to_dict()


@app.get("/api/trades/{symbol}")
def api_trades(
    symbol: str,
    limit: int = Query(30, ge=1, le=1000),
    provider: MarketProvider = Depends(get_provider),
) -> dict[str, Any]:
    return {"trades": [t.to_dict() for t in provider.recent_trades(symbol, limit)]}


@app.get("/api/candles/{symbol}")
def api_candles(
    symbol: str,
    interval: str = Query("1h"),
    limit: int = Query(200, ge=1, le=500),
    provider: MarketProvider = Depends(get_provider),
) -> dict[str, Any]:
    if interval not in INTERVALS:
        raise HTTPException(
            status_code=400,
            detail=f"بازهٔ نامعتبر «{interval}»؛ بازه‌های مجاز: {', '.join(INTERVALS)}",
        )
    sym = normalize_symbol(symbol)
    candles = provider.candles(sym, interval, limit)
    return {"symbol": sym, "interval": interval, "candles": [c.to_dict() for c in candles]}


@lru_cache(maxsize=1)
def get_runtime_keys() -> RuntimeKeyStore:
    """ذخیره‌گاه کلیدهای زمان اجرا (فایل محلی gitignore-شده؛ مسیر از تنظیمات)."""
    return RuntimeKeyStore(get_settings().keys_path)


def get_llm_client() -> LLMClient | None:
    """انتخاب سرویس LLM: حالت نمایشی → شبیه‌ساز؛ کلید از محیط یا فایل زمان اجرا → OpenRouter/سازگار با OpenAI.

    کلید هرگز در پاسخ‌ها/لاگ‌ها بازنمی‌گردد. کلید زمان اجرا را کاربر در داشبورد وارد
    می‌کند و در فایل محلی ذخیره می‌شود؛ متغیر محیطی اولویت دارد.
    """
    settings = get_settings()
    if settings.demo:
        return MockLLMClient()
    key, _source = get_runtime_keys().resolve(KEY_LLM)
    if key:
        return OpenAICompatibleClient(
            base_url=settings.llm_base_url,
            api_key=key,
            model=settings.llm_model,
            timeout_seconds=settings.llm_timeout_seconds,
            max_tokens=settings.llm_max_tokens,
            temperature=settings.llm_temperature,
        )
    return None


@app.get("/api/llm-status")
def api_llm_status(llm: LLMClient | None = Depends(get_llm_client)) -> dict[str, Any]:
    settings = get_settings()
    demo_llm = llm is not None and isinstance(llm, MockLLMClient)
    return {
        "configured": llm is not None,
        "demo": demo_llm,
        "model": llm.model if llm else None,
        "baseUrl": llm.base_url if llm else None,
        "apiKeySet": bool(settings.llm_api_key),
    }


@app.post("/api/deep-analysis/{symbol}")
def api_deep_analysis(
    symbol: str,
    interval: str = Query("1h"),
    candles: int = Query(300, ge=50, le=500),
    provider: MarketProvider = Depends(get_provider),
    llm: LLMClient | None = Depends(get_llm_client),
) -> dict[str, Any]:
    """تحلیل عمیق چند‌عاملی یک نماد (تکنیکال، جریان سفارش، ریسک) + گزارش نهایی."""
    if interval not in INTERVALS:
        raise HTTPException(
            status_code=400,
            detail=f"بازهٔ نامعتبر «{interval}»؛ بازه‌های مجاز: {', '.join(INTERVALS)}",
        )
    if llm is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "سرویس LLM تنظیم نشده است. متغیرهای محیطی OKEX_LLM_API_KEY و OKEX_LLM_MODEL را تنظیم کنید؛ "
                "کلید فقط از محیط خوانده می‌شود و هرگز در مخزن ذخیره نمی‌شود."
            ),
        )
    sym = normalize_symbol(symbol)
    try:
        report = run_deep_analysis(provider, llm, sym, interval=interval, candles_limit=candles)
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except OkexError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return report.to_dict()


@app.get("/api/analysis/{symbol}")
def api_analysis(
    symbol: str,
    interval: str = Query("1h"),
    limit: int = Query(300, ge=20, le=500),
    provider: MarketProvider = Depends(get_provider),
) -> dict[str, Any]:
    if interval not in INTERVALS:
        raise HTTPException(
            status_code=400,
            detail=f"بازهٔ نامعتبر «{interval}»؛ بازه‌های مجاز: {', '.join(INTERVALS)}",
        )
    sym = normalize_symbol(symbol)
    ticker = provider.ticker(sym)
    book = provider.order_book(sym, 50)
    candles = provider.candles(sym, interval, limit)
    return summarize(sym, ticker, book, candles, interval)


# ---------------- شبیه‌سازی معامله (paper trading) — هیچ سفارش واقعی ----------------


class PaperOrderRequest(BaseModel):
    """بدنهٔ ثبت سفارش شبیه‌سازی (مقادیر به‌صورت رشته برای دقت Decimal)."""

    symbol: str
    side: str  # buy | sell
    type: str  # LIMIT | MARKET | STOP_LIMIT | STOP_MARKET
    qty: str | float
    price: str | float | None = None
    stopPrice: str | float | None = None


@app.get("/api/paper/account")
def api_paper_account(
    refresh: bool = Query(True),
    symbol: str | None = Query(None),
    engine: PaperEngine = Depends(get_paper_engine),
) -> dict[str, Any]:
    """حساب مجازی شبیه‌سازی: موجودی‌ها، دارایی‌ها، PnL، سفارش‌های باز و تاریخچه."""
    try:
        return engine.account(refresh=refresh, symbol=normalize_symbol(symbol) if symbol else None)
    except OkexError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/paper/orders")
def api_paper_orders(
    status: str | None = Query(None),
    engine: PaperEngine = Depends(get_paper_engine),
) -> dict[str, Any]:
    orders = engine.orders(status)
    return {"orders": [o.to_dict() for o in orders]}


@app.post("/api/paper/order")
def api_paper_place_order(
    body: PaperOrderRequest,
    engine: PaperEngine = Depends(get_paper_engine),
) -> dict[str, Any]:
    """ثبت سفارش شبیه‌سازی‌شده — نقض شرایط واقعی صرافی (تیک/ناتینال/موجودی) → 400."""
    try:
        order = engine.place_order(
            body.symbol,
            body.side,
            body.type,
            qty=body.qty,
            price=body.price,
            stop_price=body.stopPrice,
        )
    except PaperOrderRejected:
        raise  # handler اختصاصی → 400
    except OkexError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return order.to_dict()


@app.post("/api/paper/orders/{order_id}/cancel")
def api_paper_cancel_order(
    order_id: str,
    engine: PaperEngine = Depends(get_paper_engine),
) -> dict[str, Any]:
    try:
        return engine.cancel_order(order_id).to_dict()
    except PaperOrderRejected:
        raise
    except OkexError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/paper/refresh")
def api_paper_refresh(engine: PaperEngine = Depends(get_paper_engine)) -> dict[str, Any]:
    """ارزیابی سفارش‌های باز (استاپ/لیمیت) با دفتر سفارش و تیکر زندهٔ عمومی."""
    try:
        events = engine.refresh()
    except OkexError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"events": events}


@app.post("/api/paper/reset")
def api_paper_reset(engine: PaperEngine = Depends(get_paper_engine)) -> dict[str, Any]:
    """بازنشانی کامل حساب شبیه‌سازی به موجودی اولیه."""
    return engine.reset()


# ---------------- کلیدهای زمان اجرا (از ورودی کاربر در داشبورد/CLI) ----------------


class KeysRequest(BaseModel):
    """بدنهٔ ذخیرهٔ کلیدها — مقادیر خالی یعنی «تغییری نکن»؛ فیلد ناشناخته ممنوع."""

    model_config = ConfigDict(extra="forbid")

    llmKey: str | None = None
    exchangeKey: str | None = None
    exchangeSecret: str | None = None


@app.get("/api/keys/status")
def api_keys_status() -> dict[str, Any]:
    """وضعیت پوشیدهٔ کلیدها — هیچ مقدار کامل بازنمی‌گرداند."""
    return get_runtime_keys().status()


@app.post("/api/keys")
def api_keys_save(body: KeysRequest) -> dict[str, Any]:
    """ذخیرهٔ کلیدهای داده‌شده در فایل زمان اجرا (gitignore-شده، دسترسی ۰۶۰۰)."""
    store = get_runtime_keys()
    try:
        sources = store.save(
            {
                KEY_LLM: body.llmKey,
                KEY_EXCHANGE_API: body.exchangeKey,
                KEY_EXCHANGE_SECRET: body.exchangeSecret,
            }
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"saved": True, "sources": sources, "status": store.status()}


@app.delete("/api/keys/{which}")
def api_keys_delete(which: str) -> dict[str, Any]:
    """حذف کلید از فایل زمان اجرا (متغیر محیطی از این مسیر پاک نمی‌شود)."""
    if which not in (KEY_LLM, KEY_EXCHANGE_API, KEY_EXCHANGE_SECRET, "all"):
        raise HTTPException(status_code=400, detail="کلید ناشناخته")
    store = get_runtime_keys()
    store.delete(which)
    return {"deleted": which, "status": store.status()}


# ---------------- معاملهٔ واقعی اسپات — فقط با تأیید دستی صریح ----------------


class LiveOrderRequest(BaseModel):
    """بدنهٔ سفارش واقعی — confirm باید دقیقاً واژهٔ تأیید باشد."""

    symbol: str
    side: str
    type: str
    qty: str | float
    price: str | float | None = None
    stopPrice: str | float | None = None
    confirm: str = ""


class LiveCancelRequest(BaseModel):
    symbol: str
    orderId: str
    confirm: str = ""


@app.get("/api/live/status")
def api_live_status(
    provider: MarketProvider = Depends(get_provider),
    service: LiveOrderService | None = Depends(get_live_service),
) -> dict[str, Any]:
    """وضعیت معاملهٔ واقعی: کلیدها، حالت نمایشی، واژهٔ تأیید."""
    keys = get_runtime_keys().status()
    return {
        "available": service is not None,
        "demo": provider.demo,
        "exchangeKeysSet": bool(keys[KEY_EXCHANGE_API]["set"] and keys[KEY_EXCHANGE_SECRET]["set"]),
        "confirmWord": CONFIRM_WORD,
        "marketsNote": (
            "سفارش MARKET به‌صورت لیمیت قابل‌اجرا از بهترین قیمت دفتر زنده ارسال می‌شود "
            "(واحد MARKET در مستندات صرافی مبهم است؛ الگوی کانکتور بررسی‌شده)."
        ),
    }


@app.post("/api/live/preview")
def api_live_preview(
    body: LiveOrderRequest,
    service: LiveOrderService | None = Depends(get_live_service),
) -> dict[str, Any]:
    """اعتبارسنجی کامل سفارش واقعی بدون ارسال — برای نمایش به کاربر پیش از تأیید."""
    if service is None:
        raise HTTPException(
            status_code=503, detail="معاملهٔ واقعی فعال نیست — ابتدا کلید صرافی را وارد کنید"
        )
    try:
        return service.preview(
            body.symbol,
            body.side,
            body.type,
            str(body.qty),
            str(body.price) if body.price is not None else None,
            str(body.stopPrice) if body.stopPrice is not None else None,
        )
    except LiveOrderRejected:
        raise
    except TradeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/live/order")
def api_live_order(
    body: LiveOrderRequest,
    service: LiveOrderService | None = Depends(get_live_service),
) -> dict[str, Any]:
    """ثبت سفارش واقعی اسپات — فقط با تأیید دستی صریح (confirm = واژهٔ تأیید)."""
    if service is None:
        raise HTTPException(
            status_code=503, detail="معاملهٔ واقعی فعال نیست — ابتدا کلید صرافی را وارد کنید"
        )
    try:
        return service.execute(
            body.symbol,
            body.side,
            body.type,
            str(body.qty),
            str(body.price) if body.price is not None else None,
            str(body.stopPrice) if body.stopPrice is not None else None,
            confirm=body.confirm,
        )
    except LiveOrderRejected:
        raise
    except TradeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/live/orders/cancel")
def api_live_cancel(
    body: LiveCancelRequest,
    service: LiveOrderService | None = Depends(get_live_service),
) -> dict[str, Any]:
    """لغو سفارش واقعی — فقط با تأیید دستی صریح."""
    if service is None:
        raise HTTPException(status_code=503, detail="معاملهٔ واقعی فعال نیست")
    try:
        return service.cancel(body.symbol, body.orderId, confirm=body.confirm)
    except LiveOrderRejected:
        raise
    except TradeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/live/balances")
def api_live_balances(
    service: LiveOrderService | None = Depends(get_live_service),
) -> dict[str, Any]:
    """موجودی واقعی حساب صرافی (فقط‌خواندنی)."""
    if service is None:
        raise HTTPException(
            status_code=503, detail="معاملهٔ واقعی فعال نیست — ابتدا کلید صرافی را وارد کنید"
        )
    try:
        return service.balances_view()
    except TradeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/live/orders")
def api_live_orders(
    symbol: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    service: LiveOrderService | None = Depends(get_live_service),
) -> dict[str, Any]:
    """سفارش‌های باز + تاریخچهٔ سفارش‌های واقعی صرافی."""
    if service is None:
        raise HTTPException(
            status_code=503, detail="معاملهٔ واقعی فعال نیست — ابتدا کلید صرافی را وارد کنید"
        )
    try:
        return service.orders_view(symbol, limit)
    except (TradeError, LiveOrderRejected) as exc:
        status = 400 if isinstance(exc, LiveOrderRejected) else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc


# ---------------- تحلیل ریسک بازار تعهدی — فقط‌خواندنی ----------------


@app.get("/api/derivatives/status")
def api_derivatives_status() -> dict[str, Any]:
    """حقایق تأییدشدهٔ بازار تعهدی + وضعیت API (فقط‌خواندنی؛ سفارش تعهدی از طریق API غیرفعال است)."""
    return PLATFORM_FACTS


@app.get("/api/derivatives/risk/{symbol}")
def api_derivatives_risk(
    symbol: str,
    side: str = Query("long"),
    leverage: int = Query(10, ge=1, le=150),
    entry: str | None = Query(None),
    interval: str = Query("1h"),
    provider: MarketProvider = Depends(get_provider),
) -> dict[str, Any]:
    """تحلیل ریسک اهرم/لیکویید بر اساس قیمت و کندل واقعی اسپات — هیچ سفارشی ساخته نمی‌شود."""
    if interval not in INTERVALS:
        raise HTTPException(
            status_code=400,
            detail=f"بازهٔ نامعتبر «{interval}»؛ بازه‌های مجاز: {', '.join(INTERVALS)}",
        )
    try:
        return analyze_leverage_risk(provider, symbol, side, leverage, entry, interval)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OkexError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# ---------------- هشدارها و پایش بازار — فقط‌خواندنی (بدون سفارش) ----------------


class AlertCreateRequest(BaseModel):
    """بدنهٔ ساخت هشدار — همان فیلدهای new_alert_rule (نام‌های camelCase برای UI)."""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    kind: str
    threshold: str
    side: str = "long"
    leverage: int = 10
    interval: str = "1h"
    oneShot: bool = True


@app.get("/api/alerts")
def api_alerts_list(store: AlertStore = Depends(get_alert_store)) -> dict[str, Any]:
    """همهٔ قواعد و رویدادهای هشدار + برچسب فارسی انواع (فقط‌خواندنی)."""
    return {
        "readOnly": True,
        "checkIntervalSeconds": get_settings().alert_interval_seconds,
        "kinds": ALERT_KIND_LABELS_FA,
        "rules": [r.to_dict() for r in store.list_rules()],
        "events": [e.to_dict() for e in reversed(store.list_events()[-50:])],
    }


@app.post("/api/alerts")
def api_alerts_create(
    body: AlertCreateRequest,
    store: AlertStore = Depends(get_alert_store),
) -> dict[str, Any]:
    """ساخت قاعدهٔ هشدار جدید — ورودی نامعتبر ۴۰۰ می‌دهد؛ هیچ سفارشی ساخته نمی‌شود."""
    try:
        rule = new_alert_rule(
            body.symbol,
            body.kind,
            body.threshold,
            body.side,
            body.leverage,
            body.interval,
            body.oneShot,
        )
        store.add_rule(rule)
    except (ValueError, OkexError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"rule": rule.to_dict(), "readOnly": True}


@app.patch("/api/alerts/{rule_id}")
def api_alerts_toggle(
    rule_id: str,
    enabled: bool = Query(...),
    store: AlertStore = Depends(get_alert_store),
) -> dict[str, Any]:
    """فعال/غیرفعال‌کردن یک قاعده."""
    for rule in store.list_rules():
        if rule.id == rule_id:
            rule.enabled = enabled
            store.update_rule(rule)
            return {"rule": rule.to_dict(), "readOnly": True}
    raise HTTPException(status_code=404, detail=f"قاعدهٔ {rule_id} یافت نشد")


@app.delete("/api/alerts/{rule_id}")
def api_alerts_delete(rule_id: str, store: AlertStore = Depends(get_alert_store)) -> dict[str, Any]:
    """حذف یک قاعدهٔ هشدار (رویدادهای گذشته می‌مانند)."""
    try:
        deleted = store.delete_rule(rule_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"قاعدهٔ {rule_id} یافت نشد")
    return {"deleted": True, "id": rule_id}


@app.post("/api/alerts/check")
def api_alerts_check(
    provider: MarketProvider = Depends(get_provider),
    store: AlertStore = Depends(get_alert_store),
) -> dict[str, Any]:
    """یک دور پایش بلافاصله — قواعد فعال را روی دادهٔ عمومی می‌سنجد (بدون سفارش)."""
    try:
        events = run_alert_check(provider, store)
    except (ValueError, OkexError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "checkedAt": int(time.time() * 1000),
        "triggered": len(events),
        "events": [e.to_dict() for e in events],
        "readOnly": True,
    }


# ---------------- دستیار استراتژی — ابتدا دو KPI از کاربر، بعد پیشنهاد/اجرا ----------------


class StrategyKPIRequest(BaseModel):
    """هر دو KPI استراتژی که کاربر در صفحهٔ اول وارد می‌کند."""

    model_config = ConfigDict(extra="forbid")

    targetProfitPct: str
    maxLossPct: str


class StrategyRunRequest(BaseModel):
    """ورودی ساخت پیشنهاد/اجرای شبیه‌سازی — بر اساس KPIهای ذخیره‌شدهٔ کاربر."""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    interval: str = "1h"
    side: str | None = None
    budgetUsdt: str | None = None


@app.get("/api/strategy")
def api_strategy_status(store: StrategyStore = Depends(get_strategy_store)) -> dict[str, Any]:
    """وضعیت گیت صفحهٔ اول: آیا کاربر هر دو KPI را وارد کرده؟ مقدارهای فعلی."""
    kpis = store.get()
    return {
        "onboarded": kpis is not None,
        "kpis": kpis.to_dict() if kpis else None,
        "kpiLabelsFa": {"targetProfitPct": "سود هدف (٪)", "maxLossPct": "حداکثر ضرر مجاز (٪)"},
        "readOnly": True,
    }


@app.post("/api/strategy/kpis")
def api_strategy_kpis_save(
    body: StrategyKPIRequest, store: StrategyStore = Depends(get_strategy_store)
) -> dict[str, Any]:
    """ذخیرهٔ دو KPI صفحهٔ اول — مقدارها را خود کاربر تعیین می‌کند."""
    try:
        kpis = new_kpis(body.targetProfitPct, body.maxLossPct)
        store.save(kpis)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"onboarded": True, "kpis": kpis.to_dict(), "readOnly": True}


@app.delete("/api/strategy/kpis")
def api_strategy_kpis_reset(store: StrategyStore = Depends(get_strategy_store)) -> dict[str, Any]:
    """بازنشانی KPIها — گیت صفحهٔ اول دوباره ظاهر می‌شود."""
    return {"cleared": store.clear()}


@app.post("/api/strategy/proposal")
def api_strategy_proposal(
    body: StrategyRunRequest,
    store: StrategyStore = Depends(get_strategy_store),
    provider: MarketProvider = Depends(get_provider),
) -> dict[str, Any]:
    """پیشنهاد معامله بر اساس دو KPI کاربر — فقط GET عمومی؛ هیچ سفارشی نمی‌زند."""
    kpis = store.get()
    if kpis is None:
        raise HTTPException(status_code=400, detail="ابتدا در صفحهٔ اول هر دو KPI را وارد کنید")
    if body.interval not in INTERVALS:
        raise HTTPException(
            status_code=400,
            detail=f"بازهٔ نامعتبر «{body.interval}»؛ بازه‌های مجاز: {', '.join(INTERVALS)}",
        )
    budget = None
    if body.budgetUsdt is not None:
        try:
            budget = Decimal(body.budgetUsdt.strip())
        except Exception as exc:
            raise HTTPException(status_code=400, detail="بودجه باید عدد باشد") from exc
    try:
        return build_proposal(provider, body.symbol, body.interval, kpis, body.side, budget)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OkexError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/strategy/execute-paper")
def api_strategy_execute_paper(
    body: StrategyRunRequest,
    store: StrategyStore = Depends(get_strategy_store),
    provider: MarketProvider = Depends(get_provider),
    engine: PaperEngine = Depends(get_paper_engine),
    positions: StrategyPositionStore = Depends(get_position_store),
) -> dict[str, Any]:
    """اجرای ورودِ پیشنهاد در شبیه‌سازی (سفارش MARKET مجازی) — هیچ سفارش واقعی نمی‌زند."""
    kpis = store.get()
    if kpis is None:
        raise HTTPException(status_code=400, detail="ابتدا در صفحهٔ اول هر دو KPI را وارد کنید")
    if body.interval not in INTERVALS:
        raise HTTPException(
            status_code=400,
            detail=f"بازهٔ نامعتبر «{body.interval}»؛ بازه‌های مجاز: {', '.join(INTERVALS)}",
        )
    budget = None
    if body.budgetUsdt is not None:
        try:
            budget = Decimal(body.budgetUsdt.strip())
        except Exception as exc:
            raise HTTPException(status_code=400, detail="بودجه باید عدد باشد") from exc
    try:
        proposal = build_proposal(provider, body.symbol, body.interval, kpis, body.side, budget)
        qty = paper_entry_qty(engine, proposal, budget)
        paper_side = "buy" if proposal["side"] == "long" else "sell"
        order = engine.place_order(proposal["symbol"], paper_side, "MARKET", qty)
    except (ValueError, PaperOrderRejected) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OkexError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    # ثبت موقعیت برای پایش خودکار TP/SL (مرحلهٔ ۸) — قیمت ورود از پر شدن واقعی‌نما
    fill_price = order.avg_fill_price
    if fill_price is None and order.fills:
        fill_price = order.fills[0].price
    if fill_price is None:
        fill_price = Decimal(proposal["entryPrice"])
    tp, sl = tp_sl_prices(fill_price, proposal["side"], kpis)
    position = positions.add(
        StrategyPosition(
            symbol=proposal["symbol"],
            side=str(proposal["side"]),
            entry_price=fill_price,
            tp_price=tp,
            sl_price=sl,
            interval=body.interval,
            paper_order_id=order.id,
        )
    )
    return {
        "proposal": proposal,
        "order": order.to_dict(),
        "monitor": position.to_dict(),
        "note": "ورود در شبیه‌سازی ثبت شد؛ موقعیت برای پایش خودکار حد سود/حد ضرر زیر نظر است — پایش فقط اعلان می‌دهد و هیچ سفارشی نمی‌سازد",
        "readOnly": True,
    }


# ---------------- پایش خودکار استراتژی — فقط اعلان، بدون سفارش ----------------


@app.get("/api/strategy/monitor")
def api_strategy_monitor(
    store: StrategyPositionStore = Depends(get_position_store),
) -> dict[str, Any]:
    """موقعیت‌های تحت پایش با شفافیت کامل: آخرین قیمت/آخرین بررسی/آخرین خطا."""
    return {
        "positions": [p.to_dict() for p in store.list_all()],
        "checkIntervalSeconds": get_settings().alert_interval_seconds,
        "readOnly": True,
        "note": "پایش فقط اعلان می‌سازد؛ هیچ سفارشی از این مسیر ساخته نمی‌شود و موجودی شبیه‌سازی تغییر نمی‌کند",
    }


@app.post("/api/strategy/monitor/check")
def api_strategy_monitor_check(
    provider: MarketProvider = Depends(get_provider),
    store: StrategyPositionStore = Depends(get_position_store),
    alerts: AlertStore = Depends(get_alert_store),
) -> dict[str, Any]:
    """یک دور پایش فوری — TP/SL موقعیت‌های باز را روی تیکر عمومی می‌سنجد (فقط اعلان)."""
    try:
        events = run_strategy_monitor(provider, store, alerts)
    except (ValueError, OkexError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "checkedAt": int(time.time() * 1000),
        "triggered": len(events),
        "events": [e.to_dict() for e in events],
        "readOnly": True,
    }


@app.delete("/api/strategy/monitor/{position_id}")
def api_strategy_monitor_delete(
    position_id: str,
    store: StrategyPositionStore = Depends(get_position_store),
) -> dict[str, Any]:
    """خروج از پایش یک موقعیت (رویدادهای گذشته در جریان هشدارها می‌مانند)."""
    try:
        deleted = store.delete(position_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"موقعیت {position_id} یافت نشد")
    return {"deleted": True, "id": position_id}


# ---------------- امنیت ورود داشبورد — رمز + TOTP اختیاری + نشست امضاشده ----------------


class LoginRequest(BaseModel):
    """ورود: رمز (+ کد TOTP فقط اگر فعال باشد). در راه‌اندازی اولیه، رمز ساخته می‌شود."""

    model_config = ConfigDict(extra="forbid")

    password: str
    code: str | None = None


@app.get("/api/auth/status")
def api_auth_status(request: Request) -> dict[str, Any]:
    """وضعیت قفل داشبورد: تنظیم‌شده بودن رمز، وضعیت نشست، فعال بودن TOTP."""
    record = get_auth_store().load()
    env_password = resolve_password_from_env()
    return {
        "configured": _dashboard_auth_enabled(),
        "authenticated": (_session_valid(request) if _dashboard_auth_enabled() else True),
        "totpEnabled": bool(record and record.get("totpSecret")),
        "envPassword": env_password is not None,
        "minPasswordLength": MIN_PASSWORD_LEN,
        "readOnly": True,
    }


@app.post("/api/auth/login")
def api_auth_login(body: LoginRequest) -> Response:
    """ورود یا ساخت رمز در راه‌اندازی اولیه — نشست در کوکی HttpOnly تنظیم می‌شود."""
    import time as _time

    now_ms = int(_time.time() * 1000)
    if login_rate_limiter.is_locked():
        raise HTTPException(
            status_code=429, detail="تلاش‌های ناموفق زیاد است — چند دقیقه بعد دوباره امتحان کنید"
        )
    env_password = resolve_password_from_env()
    store = get_auth_store()
    record = store.load()
    if env_password:
        expected_password: str | None = env_password
        password_record = None
    elif record and record.get("password"):
        expected_password = None
        password_record = record["password"]
    else:
        # راه‌اندازی اولیه: نخستین رمز ساخته می‌شود و داشبورد از این پس قفل است
        if len(body.password) < MIN_PASSWORD_LEN:
            raise HTTPException(
                status_code=400, detail=f"رمز باید حداقل {MIN_PASSWORD_LEN} نویسه باشد"
            )
        record = store.set_password(body.password)
        password_record = record["password"]
        expected_password = None
    if expected_password is not None:
        ok = hmac.compare_digest(body.password, expected_password)
    elif password_record is not None:
        ok = verify_password(body.password, password_record)
    else:
        ok = False
    if not ok:
        login_rate_limiter.record_failure()
        raise HTTPException(status_code=401, detail="رمز نادرست است")
    totp_secret = str(record.get("totpSecret")) if record and record.get("totpSecret") else None
    if env_password and record and record.get("totpSecret"):
        totp_secret = str(record["totpSecret"])
    if totp_secret:
        if not body.code or not verify_totp(totp_secret, body.code):
            raise HTTPException(status_code=401, detail="کد دومرحله‌ای نادرست یا خالی است")
    login_rate_limiter.reset()
    token = make_session_token(store.session_secret(), now_ms, SESSION_TTL_MS)
    response = JSONResponse(content={"authenticated": True, "readOnly": True})
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_MS // 1000,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


@app.post("/api/auth/logout")
def api_auth_logout() -> Response:
    """خروج — حذف کوکی نشست."""
    response = JSONResponse(content={"authenticated": False, "readOnly": True})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@app.post("/api/auth/totp/enable")
def api_auth_totp_enable(request: Request, body: LoginRequest) -> dict[str, Any]:
    """فعال‌سازی دومرحله‌ای: رمز فعلی + کد از کلید تازه — کلید یک‌بار نمایش داده می‌شود."""
    if not _session_valid(request):
        raise HTTPException(status_code=401, detail="برای این کار باید وارد شده باشید")
    if len(body.password) == 0:
        raise HTTPException(status_code=400, detail="رمز لازم است")
    env_password = resolve_password_from_env()
    store = get_auth_store()
    record = store.load() or {}
    if env_password:
        if not hmac.compare_digest(body.password, env_password):
            raise HTTPException(status_code=401, detail="رمز نادرست است")
    elif record.get("password"):
        if not verify_password(body.password, record["password"]):
            raise HTTPException(status_code=401, detail="رمز نادرست است")
    else:
        raise HTTPException(status_code=400, detail="ابتدا رمز داشبورد را بسازید")
    secret = new_totp_secret()
    store.set_totp_secret(secret)
    return {"enabled": True, "secret": secret, "otpauthUri": otpauth_uri(secret), "readOnly": True}
