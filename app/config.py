"""تنظیمات پروژه — همهٔ پیکربندی از متغیرهای محیطی خوانده می‌شود (شیوهٔ ۱۲فاکتور).

هیچ مقدار محرمانه‌ای در این فایل یا مخزن نگه داشته نمی‌شود؛ کلید API صرافی و کلید
سرویس LLM فقط از متغیرهای محیطی خوانده می‌شوند و هرگز داخل کد یا مخزن قرار نمی‌گیرند.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

from .client import BASE_URL, PUBLIC_THROTTLE_PER_MIN

DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_MIN_REQUEST_INTERVAL = 60.0 / PUBLIC_THROTTLE_PER_MIN

# سرویس LLM — پیش‌فرض OpenRouter (طبق انتخاب کاربر؛ مستندات رسمی OpenRouter):
# https://openrouter.ai/api/v1 + Authorization Bearer + مدل به شکل author/slug
DEFAULT_LLM_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_LLM_MODEL = "openrouter/auto"
DEFAULT_LLM_TIMEOUT_SECONDS = 60.0
DEFAULT_LLM_MAX_TOKENS = 1600
DEFAULT_LLM_TEMPERATURE = 0.2

# شبیه‌سازی معامله (paper trading) — کارمزد پیش‌فرض صفر چون جدول کارمزد صرافی
# در مستندات عمومی منتشر نشده است؛ کاربر می‌تواند واقعی‌ترین مقدار را تنظیم کند.
DEFAULT_PAPER_STATE_PATH = "data/paper_state.json"
DEFAULT_PAPER_START_USDT = Decimal("1000")
DEFAULT_PAPER_START_IRT = Decimal("500000000")
MAX_PAPER_FEE_PCT = 100.0

# کلیدهای زمان اجرا و حسابرسی معاملهٔ واقعی — همگی داخل gitignore-شدهٔ data/
DEFAULT_KEYS_PATH = "data/keys.json"
DEFAULT_LIVE_AUDIT_PATH = "data/live_audit.jsonl"

# هشدارهای بازار — فایل محلی gitignore-شده + دورهٔ پایش پس‌زمینه (۰ = غیرفعال)
DEFAULT_ALERTS_PATH = "data/alerts.json"
DEFAULT_ALERT_INTERVAL_SECONDS = 30.0
MIN_ALERT_INTERVAL_SECONDS = 10.0

# دستیار استراتژی — دو KPI کاربر (سود هدف / حداکثر ضرر) در فایل محلی gitignore-شده
DEFAULT_STRATEGY_PATH = "data/strategy.json"
# موقعیت‌های استراتژی تحت پایش پس‌زمینه (TP/SL) — فایل محلی gitignore-شده
DEFAULT_STRATEGY_POSITIONS_PATH = "data/strategy_positions.json"

# امنیت ورود داشبورد — هش رمز + TOTP اختیاری + کلید امضای نشست (فایل محلی ۰۶۰۰)
DEFAULT_DASHBOARD_AUTH_PATH = "data/dashboard_auth.json"


def _env_float(name: str, default: float, minimum: float = 1e-9) -> float:
    """خواندن عدد اعشاری از محیط؛ مقدار نامعتبر یا کمتر از حداقل → پیش‌فرض."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    """خواندن عدد صحیح از محیط؛ مقدار نامعتبر یا کمتر از حداقل → پیش‌فرض."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def _env_decimal(name: str, default: Decimal, minimum: Decimal = Decimal("0")) -> Decimal:
    """خواندن عدد اعشاری دقیق (Decimal) از محیط؛ نامعتبر یا کمتر از حداقل → پیش‌فرض."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = Decimal(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


@dataclass(frozen=True)
class Settings:
    """تنظیمات اجرایی برنامه (صرافی + سرویس LLM)."""

    base_url: str = BASE_URL
    demo: bool = False
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    min_request_interval: float = DEFAULT_MIN_REQUEST_INTERVAL
    # سرویس LLM — کلید فقط از متغیر محیطی خوانده می‌شود و هرگز ذخیره/لاگ نمی‌شود
    llm_base_url: str = DEFAULT_LLM_BASE_URL
    llm_api_key: str = ""
    llm_model: str = DEFAULT_LLM_MODEL
    llm_timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS
    llm_max_tokens: int = DEFAULT_LLM_MAX_TOKENS
    llm_temperature: float = DEFAULT_LLM_TEMPERATURE
    # شبیه‌سازی معامله — همهٔ مقادیر مجازی و محلی‌اند؛ هیچ ارتباطی به سفارش واقعی ندارند
    paper_fee_pct: float = 0.0
    paper_state_path: str = DEFAULT_PAPER_STATE_PATH
    paper_start_usdt: Decimal = DEFAULT_PAPER_START_USDT
    paper_start_irt: Decimal = DEFAULT_PAPER_START_IRT
    # کلیدهای زمان اجرا (فایل محلی gitignore-شده) + حسابرسی معاملهٔ واقعی
    keys_path: str = DEFAULT_KEYS_PATH
    live_audit_path: str = DEFAULT_LIVE_AUDIT_PATH
    # هشدارهای بازار — پایش پس‌زمینهٔ فقط‌خواندنی (۰ = غیرفعال)
    alerts_path: str = DEFAULT_ALERTS_PATH
    alert_interval_seconds: float = DEFAULT_ALERT_INTERVAL_SECONDS
    # دستیار استراتژی — KPIهای کاربر (فایل محلی gitignore-شده)
    strategy_path: str = DEFAULT_STRATEGY_PATH
    strategy_positions_path: str = DEFAULT_STRATEGY_POSITIONS_PATH
    # امنیت ورود داشبورد — رمز از محیط یا فایل محلی gitignore-شده
    dashboard_auth_path: str = DEFAULT_DASHBOARD_AUTH_PATH


def load_settings() -> Settings:
    """خواندن تازهٔ تنظیمات از محیط (بدون کش؛ برای آزمون مناسب است)."""
    return Settings(
        base_url=(os.environ.get("OKEX_BASE_URL", "") or BASE_URL).rstrip("/"),
        demo=os.environ.get("OKEX_DEMO", "").strip() == "1",
        timeout_seconds=_env_float("OKEX_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS),
        min_request_interval=_env_float("OKEX_MIN_REQUEST_INTERVAL", DEFAULT_MIN_REQUEST_INTERVAL),
        llm_base_url=(os.environ.get("OKEX_LLM_BASE_URL", "") or DEFAULT_LLM_BASE_URL).rstrip("/"),
        llm_api_key=os.environ.get("OKEX_LLM_API_KEY", "").strip(),
        llm_model=(os.environ.get("OKEX_LLM_MODEL", "") or DEFAULT_LLM_MODEL).strip(),
        llm_timeout_seconds=_env_float("OKEX_LLM_TIMEOUT_SECONDS", DEFAULT_LLM_TIMEOUT_SECONDS),
        llm_max_tokens=_env_int("OKEX_LLM_MAX_TOKENS", DEFAULT_LLM_MAX_TOKENS),
        llm_temperature=_env_float("OKEX_LLM_TEMPERATURE", DEFAULT_LLM_TEMPERATURE, minimum=0.0),
        paper_fee_pct=min(_env_float("OKEX_PAPER_FEE_PCT", 0.0, minimum=0.0), MAX_PAPER_FEE_PCT),
        paper_state_path=(os.environ.get("OKEX_PAPER_STATE_PATH", "") or DEFAULT_PAPER_STATE_PATH),
        paper_start_usdt=_env_decimal("OKEX_PAPER_START_USDT", DEFAULT_PAPER_START_USDT),
        paper_start_irt=_env_decimal("OKEX_PAPER_START_IRT", DEFAULT_PAPER_START_IRT),
        keys_path=(os.environ.get("OKEX_KEYS_PATH", "") or DEFAULT_KEYS_PATH),
        live_audit_path=(os.environ.get("OKEX_LIVE_AUDIT_PATH", "") or DEFAULT_LIVE_AUDIT_PATH),
        alerts_path=(os.environ.get("OKEX_ALERTS_PATH", "") or DEFAULT_ALERTS_PATH),
        alert_interval_seconds=(
            0.0
            if os.environ.get("OKEX_ALERT_INTERVAL_SECONDS", "").strip() == "0"
            else _env_float(
                "OKEX_ALERT_INTERVAL_SECONDS",
                DEFAULT_ALERT_INTERVAL_SECONDS,
                minimum=MIN_ALERT_INTERVAL_SECONDS,
            )
        ),
        strategy_path=(os.environ.get("OKEX_STRATEGY_PATH", "") or DEFAULT_STRATEGY_PATH),
        strategy_positions_path=(
            os.environ.get("OKEX_STRATEGY_POSITIONS_PATH", "") or DEFAULT_STRATEGY_POSITIONS_PATH
        ),
        dashboard_auth_path=(
            os.environ.get("OKEX_DASHBOARD_AUTH_PATH", "") or DEFAULT_DASHBOARD_AUTH_PATH
        ),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """تنظیمات کش‌شده برای استفادهٔ سرور."""
    return load_settings()
