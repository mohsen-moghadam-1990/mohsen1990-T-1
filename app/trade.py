"""کلاینت معاملهٔ اسپات اوکی‌اکسچنج با امضای HMAC (بر اساس قرارداد تأییدشده).

منابع قرارداد (بدون حدس):
- مستندات رسمی احراز هویت (docs.ok-ex.io/docs/api/authentication):
  هدرهای x-api-key / x-timestamp(میلی‌ثانیه UTC) / x-signature و فرمول امضا:
  HMAC-SHA256(secret, «METHOD\npath?query\ntimestamp» + «\n» + base64(body) وقتی بدنه هست)
- کانکتور متن‌باز بررسی‌شده (نوشته‌شده بر مستندات رسمی صرافی):
  • ثبت سفارش:  POST /hapi/v1/spot/order  بدنه {symbol, side, type, qt, price?, stopPrice?, clientOrderId?}
    نگاشت نوع: LIMIT→LIMIT ، STOP_LIMIT→STOP_LOSS_LIMIT ، STOP_MARKET→STOP_LOSS
  • لغو:        POST /hapi/v1/spot/cancel  بدنه {orderId, symbol}
  • موجودی:     GET  /hapi/v1/spot/wallet → {wallets:[{asset, balance, frozen}]}
  • سفارش باز:  GET  /hapi/v1/spot/order/open?symbol=
  • تاریخچه:    GET  /hapi/v1/spot/order/history?symbol=&limit=
  • سفارش MARKET در مستندات مبهم است (واحد USDT) → در این پروژه MARKET به‌صورت
    «لیمیت قابل‌اجرا» از بهترین قیمت دفتر زنده ارسال می‌شود (همان الگوی کانکتور).
  • سفارش هرگز به‌صورت خودکار retry نمی‌شود (attempts=1) — ابهام بعد از خطای
    شبکه با clientOrderId در سفارش‌های باز/تاریخچه حل می‌شود.
- نکتهٔ مستندشدهٔ کانکتور: تفاوت «balance» و «frozen» در پاسخ wallet در مستندات
  شفاف نیست؛ اینجا balance به‌عنوان موجودی قابل استفاده تفسیر می‌شود (همان کانکتور).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx

from .common import OkexError, unwrap_payload


class TradeError(OkexError):
    """خطای مسیر معامله (امضا، شبکه یا پاسخ صرافی)."""

    def __init__(self, message: str, http_status: int | None = None) -> None:
        self.http_status = http_status
        super().__init__(message)


class TradeAuthError(TradeError):
    """کلید/امضای نامعتبر (پاسخ احراز هویت صرافی)."""


def _jnum(value: Decimal) -> float:
    """عدد JSON برای qt/price/stopPrice — مثل کانکتور، عدد (نه رشته) ارسال می‌شود."""
    return float(value)


def generate_client_order_id(now_ms: int | None = None) -> str:
    """شناسهٔ سمت کلاینت (≤۳۲ نویسهٔ مجاز) برای حل ابهام پس از خطای شبکه."""
    stamp = int(now_ms if now_ms is not None else time.time() * 1000)
    import uuid

    return f"okxapp-{stamp}-{uuid.uuid4().hex[:8]}"


class OkexTradeClient:
    """کلاینت REST معاملهٔ اسپات با امضای HMAC — کلید/رمز فقط از RuntimeKeyStore/config می‌آیند."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str = "https://sapi.ok-ex.io",
        timeout: float = 15.0,
        transport: httpx.BaseTransport | None = None,
        time_offset_ms: int = 0,
        user_agent: str = "okex-analysis-app/0.4 (spot trading; +https://docs.ok-ex.io)",
    ) -> None:
        if not api_key or not api_secret:
            raise TradeError("کلید و رمز صرافی برای معاملهٔ واقعی الزامی است")
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = base_url.rstrip("/")
        self.time_offset_ms = time_offset_ms
        self._http = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 10.0)),
            transport=transport,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> OkexTradeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------------- امضا ----------------
    def _signature_headers(self, method: str, target: str, body: bytes | None) -> dict[str, str]:
        timestamp = str(int(time.time() * 1000) + self.time_offset_ms)
        message = f"{method.upper()}\n{target}\n{timestamp}"
        if body:
            message += "\n" + base64.b64encode(body).decode()
        signature = hmac.new(self.api_secret.encode(), message.encode(), hashlib.sha256).hexdigest()
        return {"x-api-key": self.api_key, "x-signature": signature, "x-timestamp": timestamp}

    # ---------------- ارسال ----------------
    def _send(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        target = path
        body_bytes: bytes | None = None
        if json_body is not None:
            body_bytes = json.dumps(json_body, separators=(",", ":"), ensure_ascii=False).encode(
                "utf-8"
            )
        elif params:
            target = path + "?" + urlencode(params)
        headers = self._signature_headers(method, target, body_bytes)
        if body_bytes is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = self._http.request(method, target, content=body_bytes, headers=headers)
        except httpx.TransportError as exc:
            raise TradeError(f"خطای شبکه در ارتباط با صرافی: {exc}") from exc
        if response.status_code in (401, 403):
            raise TradeAuthError(f"احراز هویت صرافی ناموفق بود (HTTP {response.status_code})")
        try:
            payload = response.json()
        except ValueError as exc:
            raise TradeError(f"پاسخ صرافی JSON نبود (HTTP {response.status_code})") from exc
        if response.status_code >= 400:
            self._raise_api(payload, response.status_code)
        return unwrap_payload(payload)

    @staticmethod
    def _raise_api(payload: Any, status: int) -> None:
        if isinstance(payload, dict):
            message = str(payload.get("msg") or payload.get("error") or payload)[:300]
            code = payload.get("code")
        else:
            message, code = str(payload)[:300], None
        raise TradeError(
            f"خطای صرافی (HTTP {status}{f'، کد {code}' if code is not None else ''}): {message}",
            status,
        )

    # ---------------- اندپوینت‌های تأییدشده ----------------
    def balances(self) -> dict[str, tuple[Decimal, Decimal]]:
        """موجودی‌ها: {asset: (balance, frozen)} — از GET /hapi/v1/spot/wallet."""
        payload = self._send("GET", "/hapi/v1/spot/wallet")
        wallets = payload.get("wallets") if isinstance(payload, dict) else payload
        if not isinstance(wallets, list):
            raise TradeError("پاسخ wallet بدون فهرست wallets")
        out: dict[str, tuple[Decimal, Decimal]] = {}
        for row in wallets:
            if not isinstance(row, dict):
                continue
            asset = str(row.get("asset") or "").upper()
            if not asset:
                continue
            try:
                balance = Decimal(str(row.get("balance") or "0"))
                frozen = Decimal(str(row.get("frozen") or "0"))
            except Exception as exc:  # noqa: BLE001 — پاسخ صرافی نباید کل را بیندازد
                raise TradeError(f"مقدار نامعتبر در موجودی {asset}") from exc
            out[asset] = (balance, frozen)
        return out

    def place_limit(
        self,
        symbol: str,
        side: str,
        quantity: Decimal,
        price: Decimal,
        order_type: str = "LIMIT",
        stop_price: Decimal | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """ثبت سفارش LIMIT / STOP_LIMIT / STOP_MARKET — هرگز retry نمی‌شود."""
        type_out = {
            "LIMIT": "LIMIT",
            "STOP_LIMIT": "STOP_LOSS_LIMIT",
            "STOP_MARKET": "STOP_LOSS",
        }.get(order_type)
        if type_out is None:
            raise TradeError(f"نوع سفارش پشتیبانی نمی‌شود: {order_type}")
        if side.upper() not in ("BUY", "SELL"):
            raise TradeError("جهت سفارش باید BUY یا SELL باشد")
        body: dict[str, Any] = {
            "symbol": symbol,
            "side": side.upper(),
            "type": type_out,
            "qt": _jnum(quantity),
            "price": _jnum(price),
        }
        if stop_price is not None:
            body["stopPrice"] = _jnum(stop_price)
        if client_order_id:
            body["clientOrderId"] = client_order_id
        answer = self._send("POST", "/hapi/v1/spot/order", json_body=body)
        if not isinstance(answer, dict) or not (answer.get("id") or answer.get("orderId")):
            raise TradeError(
                "پاسخ ثبت سفارش بدون شناسهٔ سفارش — با clientOrderId در سفارش‌های باز/تاریخچه بررسی کنید"
            )
        return answer

    def cancel(self, symbol: str, order_id: str) -> dict[str, Any]:
        """لغو سفارش — POST /hapi/v1/spot/cancel."""
        result = self._send(
            "POST",
            "/hapi/v1/spot/cancel",
            json_body={"orderId": order_id, "symbol": symbol},
        )
        if not isinstance(result, dict):
            return {"orderId": order_id, "symbol": symbol}
        return result

    def open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """سفارش‌های باز — GET /hapi/v1/spot/order/open."""
        params = {"symbol": symbol} if symbol else None
        payload = self._send("GET", "/hapi/v1/spot/order/open", params=params)
        rows = payload.get("orders") if isinstance(payload, dict) else payload
        return [r for r in (rows or []) if isinstance(r, dict)]

    def order_history(self, symbol: str, limit: int = 50) -> list[dict[str, Any]]:
        """تاریخچهٔ سفارش‌ها — GET /hapi/v1/spot/order/history."""
        payload = self._send(
            "GET",
            "/hapi/v1/spot/order/history",
            params={"symbol": symbol, "limit": max(1, min(int(limit), 100))},
        )
        rows = payload.get("orders") if isinstance(payload, dict) else payload
        return [r for r in (rows or []) if isinstance(r, dict)]
