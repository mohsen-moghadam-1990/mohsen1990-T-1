"""تنظیمات پروژه — همهٔ پیکربندی از متغیرهای محیطی خوانده می‌شود (شیوهٔ ۱۲فاکتور).

هیچ مقدار محرمانه‌ای در این فایل یا مخزن نگه داشته نمی‌شود؛ در مراحل بعدی، کلید API
فقط از متغیر محیطی خوانده خواهد شد و هرگز داخل کد یا مخزن قرار نمی‌گیرد.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

from .client import BASE_URL, PUBLIC_THROTTLE_PER_MIN

DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_MIN_REQUEST_INTERVAL = 60.0 / PUBLIC_THROTTLE_PER_MIN


def _env_float(name: str, default: float) -> float:
    """خواندن عدد اعشاری از محیط؛ مقدار نامعتبر یا غیرمثبت → پیش‌فرض."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass(frozen=True)
class Settings:
    """تنظیمات اجرایی برنامه."""

    base_url: str = BASE_URL
    demo: bool = False
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    min_request_interval: float = DEFAULT_MIN_REQUEST_INTERVAL


def load_settings() -> Settings:
    """خواندن تازهٔ تنظیمات از محیط (بدون کش؛ برای آزمون مناسب است)."""
    return Settings(
        base_url=(os.environ.get("OKEX_BASE_URL", "") or BASE_URL).rstrip("/"),
        demo=os.environ.get("OKEX_DEMO", "").strip() == "1",
        timeout_seconds=_env_float("OKEX_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS),
        min_request_interval=_env_float("OKEX_MIN_REQUEST_INTERVAL", DEFAULT_MIN_REQUEST_INTERVAL),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """تنظیمات کش‌شده برای استفادهٔ سرور."""
    return load_settings()
