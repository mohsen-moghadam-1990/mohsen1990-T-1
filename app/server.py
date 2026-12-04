"""سرور وب فقط‌خواندنی برای نمایش و تحلیل اولیهٔ بازار اوکی‌اکسچنج.

- هیچ کلید API در این سرویس وجود ندارد؛ همهٔ داده‌ها از اندپوینت‌های عمومی می‌آید.
- با متغیر محیطی OKEX_DEMO=1 دادهٔ ساختگی (حالت نمایشی) سرو می‌شود — فقط برای پیش‌نمایش UI.
- اجرا:  uvicorn app.server:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from .analysis import summarize
from .client import INTERVALS, OkexClient
from .common import InvalidSymbolError, OkexError, normalize_symbol
from .demo import DemoProvider

STATIC_DIR = Path(__file__).resolve().parent / "static"


class MarketProvider(Protocol):
    """حداقل رابطی که سرور از منبع داده انتظار دارد (OkexClient یا DemoProvider)."""

    base_url: str
    demo: bool
    read_only: bool

    def pairs(self) -> list[Any]: ...
    def tickers(self) -> list[Any]: ...
    def ticker(self, symbol: str) -> Any: ...
    def order_book(self, symbol: str, limit: int) -> Any: ...
    def recent_trades(self, symbol: str, limit: int) -> list[Any]: ...
    def candles(self, symbol: str, interval: str, limit: int) -> list[Any]: ...


@lru_cache(maxsize=1)
def get_provider() -> MarketProvider:
    if os.environ.get("OKEX_DEMO") == "1":
        return DemoProvider()
    return OkexClient()


app = FastAPI(title="OK-EX Market Viewer (read-only)", version="0.1.0")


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
def api_meta(provider: MarketProvider = Depends(get_provider)) -> dict:
    return {
        "base_url": provider.base_url,
        "demo": bool(getattr(provider, "demo", False)),
        "read_only": True,
        "doc": "https://docs.ok-ex.io",
        "version": "0.1.0",
    }


@app.get("/api/pairs")
def api_pairs(provider: MarketProvider = Depends(get_provider)) -> dict:
    return {"pairs": [p.to_dict() for p in provider.pairs()]}


@app.get("/api/tickers")
def api_tickers(provider: MarketProvider = Depends(get_provider)) -> dict:
    rows = [t.to_dict() for t in provider.tickers()]
    rows.sort(key=lambda r: float(r["quoteVolume"] or 0), reverse=True)
    return {"tickers": rows}


@app.get("/api/ticker/{symbol}")
def api_ticker(symbol: str, provider: MarketProvider = Depends(get_provider)) -> dict:
    return provider.ticker(symbol).to_dict()


@app.get("/api/book/{symbol}")
def api_book(symbol: str, limit: int = Query(20, ge=1, le=100), provider: MarketProvider = Depends(get_provider)) -> dict:
    return provider.order_book(symbol, limit).to_dict()


@app.get("/api/trades/{symbol}")
def api_trades(symbol: str, limit: int = Query(30, ge=1, le=1000), provider: MarketProvider = Depends(get_provider)) -> dict:
    return {"trades": [t.to_dict() for t in provider.recent_trades(symbol, limit)]}


@app.get("/api/candles/{symbol}")
def api_candles(
    symbol: str,
    interval: str = Query("1h"),
    limit: int = Query(200, ge=1, le=500),
    provider: MarketProvider = Depends(get_provider),
) -> dict:
    if interval not in INTERVALS:
        raise HTTPException(status_code=400, detail=f"بازهٔ نامعتبر «{interval}»؛ بازه‌های مجاز: {', '.join(INTERVALS)}")
    sym = normalize_symbol(symbol)
    candles = provider.candles(sym, interval, limit)
    return {"symbol": sym, "interval": interval, "candles": [c.to_dict() for c in candles]}


@app.get("/api/analysis/{symbol}")
def api_analysis(
    symbol: str,
    interval: str = Query("1h"),
    limit: int = Query(300, ge=20, le=500),
    provider: MarketProvider = Depends(get_provider),
) -> dict:
    if interval not in INTERVALS:
        raise HTTPException(status_code=400, detail=f"بازهٔ نامعتبر «{interval}»؛ بازه‌های مجاز: {', '.join(INTERVALS)}")
    sym = normalize_symbol(symbol)
    ticker = provider.ticker(sym)
    book = provider.order_book(sym, 50)
    candles = provider.candles(sym, interval, limit)
    return summarize(sym, ticker, book, candles, interval)
