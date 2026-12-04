"""کلاینت REST فقط‌خواندنی برای اوکی‌اکسچنج ایرانی (ok-ex.io).

قواعد امنیتی این فایل (مرحلهٔ ۱):
- فقط درخواست‌های GET به مسیرهای عمومی زیر /api/v1/spot/public/ مجاز است؛
  هر چیز دیگری با ReadOnlyViolationError رد می‌شود.
- هیچ کلید API یا امضایی در این کد وجود ندارد و نباید اضافه شود.
- هاست رسمی: https://sapi.ok-ex.io  (مستندات: https://docs.ok-ex.io)
"""

from __future__ import annotations

import threading
import time
from typing import Any

import httpx

from .common import (
    SUCCESS_CODES,
    NetworkError,
    ReadOnlyViolationError,
    UnexpectedResponseError,
    normalize_symbol,
    unwrap_payload,
)
from .models import Candle, OrderBook, Pair, Ticker, Trade

BASE_URL = "https://sapi.ok-ex.io"
PUBLIC_PREFIX = "/api/v1/spot/public/"

# محدودیت تخمینی مسیرهای عمومی (از کانکتور بررسی‌شده): ~120 درخواست در دقیقه
PUBLIC_THROTTLE_PER_MIN = 120

INTERVALS = ("1m", "5m", "15m", "1h", "4h", "1d")
INTERVAL_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}

BOOK_LIMITS = (5, 10, 20, 50, 100)
TRADES_LIMIT_MAX = 1000
CANDLES_LIMIT_MAX = 500


class _MinIntervalLimiter:
    """محدودکنندهٔ نرخ ساده: حداقل فاصلهٔ زمانی بین دو درخواست."""

    def __init__(self, min_interval: float) -> None:
        self._min = min_interval
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait(self) -> None:
        if self._min <= 0:
            return
        with self._lock:
            now = time.monotonic()
            delay = self._next_at - now
            if delay > 0:
                time.sleep(delay)
                now = time.monotonic()
            self._next_at = max(now, self._next_at) + self._min


def _raise_for_error_body(response: httpx.Response) -> None:
    """برای پاسخ‌های 4xx/5xx: اگر بدنه JSON با «code» بود خطای ApiError بده؛ وگرنه خطای عمومی.

    نماد نامعتبر از صرافی: HTTP 400 با {"code":118,"error":"نماد نامعتبر است"}.
    """
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict) and "code" in payload:
        try:
            code = int(str(payload.get("code")))
        except (TypeError, ValueError):
            code = None
        if code is not None and code not in SUCCESS_CODES:
            unwrap_payload(payload)  # InvalidSymbolError یا ApiError می‌سازد
    snippet = (response.text or "")[:200]
    raise UnexpectedResponseError(
        f"HTTP {response.status_code} از {response.request.url.path}: {snippet}"
    )


def _as_list(payload: Any, keys: tuple[str, ...]) -> list[Any]:
    """استخراج فهرست از پاسخ (برهنه یا پیچیده در یکی از کلیدهای داده‌شده)."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for k in keys:
            value = payload.get(k)
            if isinstance(value, list):
                return value
    raise UnexpectedResponseError("شکل پاسخ انتظار نمی‌رفت؛ فهرستی یافت نشد")


class OkexClient:
    """کلاینت REST فقط‌خواندنی برای اندپوینت‌های عمومی بازار.

    نمونه:
        with OkexClient() as c:
            t = c.ticker("BTC-USDT")
    """

    demo = False
    read_only = True

    def __init__(
        self,
        base_url: str = BASE_URL,
        timeout: float = 15.0,
        min_request_interval: float = 60.0 / PUBLIC_THROTTLE_PER_MIN,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        user_agent: str = "okex-analysis-app/0.1 (read-only; +https://docs.ok-ex.io)",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self._http = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 10.0)),
            transport=transport,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            follow_redirects=True,
        )
        self._limiter = _MinIntervalLimiter(min_request_interval)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> OkexClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------------- HTTP ----------------
    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not path.startswith(PUBLIC_PREFIX):
            raise ReadOnlyViolationError(
                f"در این مرحله فقط مسیرهای عمومی ({PUBLIC_PREFIX}…) مجازند؛ درخواست به {path} رد شد"
            )
        self._limiter.wait()
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self._http.get(path, params=params)
            except httpx.TransportError as exc:
                last_error = NetworkError(f"خطای شبکه در اتصال به {self.base_url}: {exc}")
                if attempt < self.max_retries:
                    time.sleep(0.6 * (attempt + 1))
                    continue
                raise last_error from exc
            if response.status_code >= 400:
                _raise_for_error_body(response)
            try:
                payload = response.json()
            except ValueError as exc:
                raise UnexpectedResponseError(f"پاسخ از {path} JSON نبود") from exc
            return unwrap_payload(payload)
        raise last_error or NetworkError("خطای شبکه ناشناخته")  # دست‌نیافتنی

    # ---------------- دادهٔ عمومی بازار ----------------
    def pairs(self) -> list[Pair]:
        """فهرست جفت‌ارزها: GET /api/v1/spot/public/pairs"""
        rows = _as_list(self._get(PUBLIC_PREFIX + "pairs"), ("pairs", "res", "data"))
        return [Pair.from_api(r) for r in rows if isinstance(r, dict)]

    def tickers(self) -> list[Ticker]:
        """تیکر همهٔ نمادها: GET /api/v1/spot/public/tickers"""
        payload = self._get(PUBLIC_PREFIX + "tickers")
        if isinstance(payload, dict) and isinstance(payload.get("tickers"), list):
            rows = payload["tickers"]
        else:
            rows = _as_list(payload, ("tickers", "res", "data"))
        return [Ticker.from_api(r) for r in rows if isinstance(r, dict)]

    def ticker(self, symbol: str) -> Ticker:
        """تیکر یک نماد: GET /api/v1/spot/public/ticker/{symbol}"""
        sym = normalize_symbol(symbol)
        payload = self._get(PUBLIC_PREFIX + "ticker/" + sym)
        if isinstance(payload, list):
            payload = payload[0] if payload and isinstance(payload[0], dict) else {}
        if not isinstance(payload, dict):
            raise UnexpectedResponseError(f"پاسخ تیکر {sym} انتظار نمی‌رفت")
        t = Ticker.from_api(payload)
        if t.last_price is None:
            raise UnexpectedResponseError(f"قیمتی برای {sym} در پاسخ یافت نشد")
        return t

    def order_book(self, symbol: str, limit: int = 20) -> OrderBook:
        """دفتر سفارش: GET /api/v1/spot/public/books?symbol=&limit= (limit مجاز: 5/10/20/50/100)"""
        sym = normalize_symbol(symbol)
        size = next((n for n in BOOK_LIMITS if n >= max(1, min(int(limit), 100))), 100)
        payload = self._get(PUBLIC_PREFIX + "books", {"symbol": sym, "limit": size})
        if not isinstance(payload, dict):
            raise UnexpectedResponseError(f"پاسخ دفتر سفارش {sym} انتظار نمی‌رفت")
        return OrderBook.from_api(payload, symbol=sym)

    def recent_trades(self, symbol: str, limit: int = 100) -> list[Trade]:
        """معاملات اخیر: GET /api/v1/spot/public/trades?symbol=&limit= (حداکثر 1000)"""
        sym = normalize_symbol(symbol)
        n = max(1, min(int(limit), TRADES_LIMIT_MAX))
        rows = _as_list(
            self._get(PUBLIC_PREFIX + "trades", {"symbol": sym, "limit": n}),
            ("trades", "res", "data"),
        )
        return [Trade.from_api(r) for r in rows if isinstance(r, dict)]

    def candles(
        self,
        symbol: str,
        interval: str = "1h",
        limit: int = 200,
        start_ms: int | None = None,
        end_ms: int | None = None,
        strict_intervals: bool = True,
    ) -> list[Candle]:
        """کندل‌ها: GET /api/v1/spot/public/candles (بازه‌ها: 1m/5m/15m/1h/4h/1d؛ حداکثر 500).

        پاسخ صرافی «جدید به قدیم» است؛ خروجی این متد قدیم→جدید مرتب می‌شود و
        میله‌های خارج از شبکهٔ بازهٔ زمانی (مثل کانکتور بررسی‌شده) حذف می‌شوند.
        """
        if interval not in INTERVALS:
            raise ValueError(f"بازهٔ نامعتبر «{interval}»؛ بازه‌های مجاز: {', '.join(INTERVALS)}")
        sym = normalize_symbol(symbol)
        n = max(1, min(int(limit), CANDLES_LIMIT_MAX))
        params: dict[str, Any] = {"symbol": sym, "interval": interval, "limit": n}
        if start_ms is not None:
            params["startTime"] = int(start_ms)
        if end_ms is not None:
            params["endTime"] = int(end_ms)
        rows = _as_list(self._get(PUBLIC_PREFIX + "candles", params), ("res", "data", "candles"))
        step = INTERVAL_MS[interval]
        out: list[Candle] = []
        for r in rows:
            candle = Candle.from_api(r)
            if candle is None:
                continue
            if strict_intervals and candle.open_time % step:
                continue  # میلهٔ خارج از شبکهٔ بازه — مطابق رفتار کانکتور بررسی‌شده حذف می‌شود
            out.append(candle)
        out.sort(key=lambda c: c.open_time)
        return out
