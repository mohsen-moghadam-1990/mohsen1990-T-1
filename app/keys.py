"""دریافت و نگهداری کلیدهای API در زمان اجرا — از ورودی کاربر، هرگز در مخزن.

قواعد امنیتی:
- کلیدها فقط در فایل محلی gitignore-شده (پیش‌فرض data/keys.json با دسترسی ۰۶۰۰)
  یا متغیرهای محیطی نگه داشته می‌شوند؛ هرگز در مخزن، لاگ یا پاسخ‌های API.
- اولویت: متغیر محیطی > فایل زمان اجرا (فایل برای «دریافت از کاربر در زمان اجرا» است).
- هیچ تابعی مقدار کامل کلید را در پاسخ سرور بازنمی‌گرداند؛ فقط وضعیت پوشیده (masked).
- حذف کلید از فایل فقط با اندپوینت DELETE ممکن است؛ متغیر محیطی فقط از محیط پاک می‌شود.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# نام‌ها در فایل زمان اجرا؛ هرگز جز این کلیدها را ذخیره نکنید
KEY_EXCHANGE_API = "exchangeKey"
KEY_EXCHANGE_SECRET = "exchangeSecret"
KEY_LLM = "llmKey"

_ALLOWED = (KEY_EXCHANGE_API, KEY_EXCHANGE_SECRET, KEY_LLM)

# متغیر محیطی معادل هر کلید (اولویت بالاتر از فایل)
ENV_FOR = {
    KEY_EXCHANGE_API: "OKEX_EXCHANGE_API_KEY",
    KEY_EXCHANGE_SECRET: "OKEX_EXCHANGE_API_SECRET",
    KEY_LLM: "OKEX_LLM_API_KEY",
}


def mask_secret(value: str | None) -> str | None:
    """پوشاندن مقدار برای نمایش: فقط چند نویسهٔ اول/آخر."""
    if not value:
        return None
    text = str(value)
    if len(text) <= 8:
        return "••••"
    return f"{text[:4]}••••{text[-4:]}"


class RuntimeKeyStore:
    """ذخیره‌گاه کلیدهای زمان اجرا — فایل محلی با دسترسی محدود و نوشتن اتمی."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    # ---------------- خواندن ----------------
    def resolve(self, which: str) -> tuple[str | None, str]:
        """کلید درخواستی را برمی‌گرداند: (مقدار، منبع) — منبع: env | file | none."""
        if which not in _ALLOWED:
            raise ValueError(f"کلید ناشناخته: {which}")
        env_value = os.environ.get(ENV_FOR[which], "").strip()
        if env_value:
            return env_value, "env"
        file_value = (self.load().get(which) or "").strip()
        if file_value:
            return file_value, "file"
        return None, "none"

    def load(self) -> dict[str, str]:
        with self._lock:
            return self._load_unlocked()

    def _load_unlocked(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: str(v) for k, v in data.items() if k in _ALLOWED and str(v).strip()}

    # ---------------- نوشتن/حذف ----------------
    def save(self, values: Mapping[str, str | None]) -> dict[str, str]:
        """ذخیرهٔ کلیدهای داده‌شده در فایل زمان اجرا؛ خروجی: منبع هر کلید پس از ذخیره."""
        with self._lock:
            current = self._load_unlocked()
            for which, value in values.items():
                if which not in _ALLOWED:
                    raise ValueError(f"کلید ناشناخته: {which}")
                if value is None or not str(value).strip():
                    continue  # مقدار خالی یعنی «دست نزن»
                current[which] = str(value).strip()
            self._write_unlocked(current)
            return self._sources_unlocked(current)

    def delete(self, which: str) -> None:
        """حذف کلید از فایل (متغیر محیطی از این مسیر پاک نمی‌شود)."""
        if which not in _ALLOWED and which != "all":
            raise ValueError(f"کلید ناشناخته: {which}")
        with self._lock:
            if which == "all":
                self._write_unlocked({})
                return
            current = self._load_unlocked()
            current.pop(which, None)
            self._write_unlocked(current)

    def _write_unlocked(self, values: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)  # فقط کاربر فعلی
        except OSError:
            pass

    # ---------------- وضعیت (پوشیده) ----------------
    def _sources_unlocked(self, values: dict[str, str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for which in _ALLOWED:
            if which in values and values[which]:
                out[which] = "file"
            elif os.environ.get(ENV_FOR[which], "").strip():
                out[which] = "env"
            else:
                out[which] = "none"
        return out

    def status(self) -> dict[str, Any]:
        """وضعیت پوشیدهٔ کلیدها — هیچ مقدار کامل اینجا بازنمی‌گردد."""
        with self._lock:
            values = self._load_unlocked()
        result: dict[str, Any] = {}
        for which in _ALLOWED:
            env_value = os.environ.get(ENV_FOR[which], "").strip()
            file_value = values.get(which)
            active = env_value or (file_value or "")
            result[which] = {
                "set": bool(active),
                "source": "env" if env_value else ("file" if file_value else "none"),
                "masked": mask_secret(active),
                "envVar": ENV_FOR[which],
            }
        return result
