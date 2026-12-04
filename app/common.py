"""ابزارها و خطاهای مشترک کلاینت اوکی‌اکسچنج.

مبنا و قواعد از مستندات رسمی (docs.ok-ex.io) و کانکتور متن‌باز بررسی‌شده استخراج شده است:
- هاست API: https://sapi.ok-ex.io
- قالب نماد: «BASE-QUOTE» مثل BTC-USDT یا USDT-IRT
- برخی پاسخ‌ها به شکل {"code":100,"msg":"...","data":...} و برخی برهنه می‌آیند
"""

from __future__ import annotations

from typing import Any

SUCCESS_CODES = (0, 100, 200)
QUOTES = ("USDT", "IRT")


class OkexError(Exception):
    """خطای پایهٔ پروژه."""


class ApiError(OkexError):
    """خطای منطقی برگشتی از API (کد داخل بدنهٔ پاسخ)."""

    def __init__(self, code: Any, message: str, http_status: int | None = None) -> None:
        self.code = code
        self.message = message
        self.http_status = http_status
        suffix = f" (http {http_status})" if http_status else ""
        super().__init__(f"کد {code}{suffix}: {message}")


class InvalidSymbolError(ApiError):
    """کد ۱۱۸ صرافی: نماد نامعتبر است."""

    def __init__(self, message: str = "نماد نامعتبر است", http_status: int | None = None) -> None:
        super().__init__(118, message, http_status)


class ReadOnlyViolationError(OkexError):
    """درخواست به مسیر غیرعمومی — در مرحلهٔ فقط‌خواندنی ممنوع است."""


class NetworkError(OkexError):
    """خطای شبکه/تایم‌اوت در اتصال به صرافی."""


class UnexpectedResponseError(OkexError):
    """پاسخی که JSON نبود یا شکل مورد انتظار را نداشت."""


def unwrap_payload(payload: Any) -> Any:
    """بازکردن پوستهٔ {"code":...,"data":...} اگر وجود داشته باشد؛ کدهای خطا به استثناء تبدیل می‌شوند."""
    if (
        isinstance(payload, dict)
        and "code" in payload
        and ("data" in payload or "msg" in payload or "error" in payload)
    ):
        raw_code = payload.get("code")
        try:
            code: Any = int(raw_code)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            code = raw_code
        if code is None or code in SUCCESS_CODES:
            data = payload.get("data")
            return data if data is not None else payload
        if code == 118:
            raise InvalidSymbolError(
                str(payload.get("error") or payload.get("msg") or "نماد نامعتبر است")
            )
        raise ApiError(code, str(payload.get("msg") or payload.get("error") or payload))
    return payload


def normalize_symbol(symbol: str) -> str:
    """همسان‌سازی نماد به قالب رسمی «BASE-QUOTE».

    «btcusdt»، «BTC/USDT»، «btc_usdt» همه به «BTC-USDT» می‌رسند.
    """
    s = (symbol or "").strip().upper().replace("_", "-").replace("/", "-")
    if not s:
        raise ValueError("نماد خالی است")
    if "-" in s:
        base, _, quote = s.partition("-")
    else:
        base, quote = "", ""
        for q in QUOTES:
            if s.endswith(q) and len(s) > len(q):
                base, quote = s[: -len(q)], q
                break
        if not quote:
            raise ValueError(
                f"نمی‌توان ارز پایه/مقصد را از {symbol!r} تشخیص داد؛ از قالبی مثل BTC-USDT استفاده کنید"
            )
    if not base or not quote:
        raise ValueError(f"نماد نامعتبر: {symbol!r}")
    return f"{base}-{quote}"
