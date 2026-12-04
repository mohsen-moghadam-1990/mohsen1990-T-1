"""سرور وب فقط‌خواندنی برای نمایش و تحلیل اولیهٔ بازار اوکی‌اکسچنج.

- هیچ کلید API در این سرویس وجود ندارد؛ همهٔ داده‌ها از اندپوینت‌های عمومی می‌آید.
- با متغیر محیطی OKEX_DEMO=1 دادهٔ ساختگی (حالت نمایشی) سرو می‌شود — فقط برای پیش‌نمایش UI.
- پیکربندی از app/config.py خوانده می‌شود (متغیرهای محیطی؛ شیوهٔ ۱۲فاکتور).
- اجرا:  uvicorn app.server:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from . import __version__
from .agents.pipeline import run_deep_analysis
from .analysis import summarize
from .client import INTERVALS, OkexClient
from .common import InvalidSymbolError, OkexError, normalize_symbol
from .config import get_settings
from .demo import DemoProvider
from .llm.client import LLMClient, LLMError, MockLLMClient, OpenAICompatibleClient
from .models import Candle, OrderBook, Pair, Ticker, Trade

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


app = FastAPI(title="OK-EX Market Viewer (read-only)", version=__version__)


@app.exception_handler(OkexError)
async def okex_error_handler(request: Request, exc: OkexError) -> JSONResponse:
    status = 400 if isinstance(exc, InvalidSymbolError) else 502
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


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
def get_llm_client() -> LLMClient | None:
    """انتخاب سرویس LLM بر اساس تنظیمات: حالت نمایشی → شبیه‌ساز؛ با کلید → سازگار با OpenAI؛ وگرنه هیچ.

    کلید فقط از متغیر محیطی خوانده می‌شود و هرگز در پاسخ‌ها/لاگ‌ها بازنمی‌گردد.
    """
    settings = get_settings()
    if settings.demo:
        return MockLLMClient()
    if settings.llm_api_key:
        return OpenAICompatibleClient(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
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
