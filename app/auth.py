"""امنیت ورود به داشبورد — رمز + TOTP اختیاری + نشست امضاشده، همه با کتابخانهٔ استاندارد.

الگو از نمونهٔ واقعی بررسی‌شدهٔ همین ایده (gisoo-trader: auth.py + totp.py):
- رمز هرگز خام ذخیره نمی‌شود؛ هش با PBKDF2-HMAC-SHA256 (تابع استاندارد hashlib)
  با salt تصادفی — رمزنگاری متعارف بدون وابستگی جدید؛
- TOTP مطابق RFC 6238 (HMAC-SHA1، گام ۳۰ ثانیه، ۶ رقم، پنجرهٔ ±۱ گام — همان
  رفتار valid_window=1 در pyotp نمونهٔ واقعی)؛ بردارهای رسمی RFC در آزمون‌ها؛
- نشست: توکن امضاشدهٔ HMAC-SHA256 با انقضا (۷ روز) در کوکی HttpOnly؛
- محدودسازی تلاش ورود: ۵ خطا در ۵ دقیقه → قفل موقت (الگوی رایج اپ‌های واقعی).

مرز محافظت: مسیرهای /api/keys، /api/live، /api/paper، /api/alerts، /api/strategy
محافظت می‌شوند؛ دادهٔ عمومی بازار و /api/auth باز می‌مانند.
راه‌اندازی اولیه (bootstrap): اگر نه متغیر محیطی OKEX_DASHBOARD_PASSWORD باشد و
نه فایل پیکربندی، داشبورد باز است و نخستین «ساخت رمز» در UI آن را قفل می‌کند؛
برای حالت سخت‌گیرانه از ابتدا متغیر محیطی را تنظیم کنید (اولویت با محیط است).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

SESSION_COOKIE = "okex_session"
SESSION_TTL_MS = 7 * 24 * 3600 * 1000  # یک هفته
DEFAULT_PBKDF2_ITERATIONS = 600_000  # توصیهٔ رایج برای PBKDF2-SHA256
MIN_PASSWORD_LEN = 8
TOTP_STEP_SECONDS = 30
TOTP_DIGITS = 6
TOTP_WINDOW = 1  # ±۱ گام — همان valid_window=1 نمونهٔ واقعی

LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 300


# ---------------- هش رمز (PBKDF2-HMAC-SHA256 — تابع استاندارد) ----------------


def hash_password(
    password: str, salt: bytes | None = None, iterations: int = DEFAULT_PBKDF2_ITERATIONS
) -> dict[str, Any]:
    """هش رمز با PBKDF2-HMAC-SHA256 و salt تصادفی — خروجی فقط برای فایل محلی ۰۶۰۰."""
    if not password:
        raise ValueError("رمز خالی است")
    salt_bytes = salt if salt is not None else secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, iterations)
    return {
        "algorithm": "pbkdf2-sha256",
        "salt": salt_bytes.hex(),
        "iterations": iterations,
        "hash": derived.hex(),
    }


def verify_password(password: str, record: dict[str, Any]) -> bool:
    """بررسی رمز در برابر رکورد هش — مقایسهٔ زمان‌ثابت."""
    try:
        salt = bytes.fromhex(str(record["salt"]))
        iterations = int(record["iterations"])
        expected = str(record["hash"])
        derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(derived.hex(), expected)
    except (KeyError, ValueError, TypeError):
        return False


# ---------------- TOTP (RFC 6238 — HMAC-SHA1، گام ۳۰، ۶ رقم) ----------------


def new_totp_secret() -> str:
    """کلید تصادفی base32 (RFC 4648) برای ثبت در اپ احرازکننده."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    return "".join(secrets.choice(alphabet) for _ in range(32))


def otpauth_uri(secret: str, label: str = "OK-EX Dashboard") -> str:
    """نشانی ثبت در اپ احرازکننده — همان قالب provisioning_uri نمونهٔ واقعی."""
    from urllib.parse import quote

    return f"otpauth://totp/{quote(label)}?secret={secret}&issuer=OK-EX&digits={TOTP_DIGITS}&period={TOTP_STEP_SECONDS}"


def _hotp(key: bytes, counter: int, digits: int = TOTP_DIGITS) -> str:
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (
        (digest[offset] & 0x7F) << 24
        | digest[offset + 1] << 16
        | digest[offset + 2] << 8
        | digest[offset + 3]
    ) % (10**digits)
    return str(code).zfill(digits)


def totp_at(
    secret_b32: str, time_seconds: int, step: int = TOTP_STEP_SECONDS, digits: int = TOTP_DIGITS
) -> str:
    """کد TOTP در زمان مشخص — RFC 6238 (HMAC-SHA1)."""
    key = base64.b32decode(secret_b32, casefold=True)
    return _hotp(key, int(time_seconds) // step, digits)


def _normalize_code(code: str) -> str:
    return str(code).strip().replace(" ", "").replace("-", "")


def verify_totp(
    secret_b32: str, code: str, now_seconds: int | None = None, window: int = TOTP_WINDOW
) -> bool:
    """بررسی کد با پنجرهٔ ±window گام (رفتار valid_window=1 نمونهٔ واقعی) — مقایسهٔ زمان‌ثابت."""
    normalized = _normalize_code(code)
    if not normalized.isdigit() or len(normalized) != TOTP_DIGITS:
        return False
    now = int(time.time()) if now_seconds is None else int(now_seconds)
    current_step = now // TOTP_STEP_SECONDS
    key = base64.b32decode(secret_b32, casefold=True)
    for candidate_step in range(current_step - window, current_step + window + 1):
        if candidate_step < 0:
            continue  # شمارندهٔ منفی نداریم
        candidate = _hotp(key, candidate_step, TOTP_DIGITS)
        if hmac.compare_digest(candidate, normalized):
            return True
    return False


# ---------------- نشست امضاشده (HMAC-SHA256 با انقضا) ----------------


def new_session_secret() -> str:
    return secrets.token_bytes(32).hex()


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def make_session_token(session_secret_hex: str, now_ms: int, ttl_ms: int = SESSION_TTL_MS) -> str:
    """توکن نشست: body(base64url JSON) + امضای HMAC-SHA256 — قابل‌بازبینی و با انقضا."""
    payload = {"exp": now_ms + ttl_ms, "v": 1}
    body = _b64u(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(
        bytes.fromhex(session_secret_hex), body.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{body}.{signature}"


def verify_session_token(session_secret_hex: str, token: str, now_ms: int) -> bool:
    """اعتبار توکن: امضا درست + منقضی نشده باشد."""
    try:
        body, signature = token.split(".", 1)
        expected = hmac.new(
            bytes.fromhex(session_secret_hex), body.encode("ascii"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return False
        padded = body + "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        if payload.get("v") != 1:
            return False
        exp = payload.get("exp")
        return isinstance(exp, int) and now_ms < exp
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return False


# ---------------- محدودسازی تلاش ورود (در حافظهٔ پردازش) ----------------


class LoginRateLimiter:
    """۵ خطا در پنجرهٔ ۵ دقیقه‌ای → قفل موقت؛ ورود موفق شمارنده را پاک می‌کند."""

    def __init__(
        self, max_failures: int = LOGIN_MAX_FAILURES, window_seconds: int = LOGIN_WINDOW_SECONDS
    ) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: deque[int] = deque()
        self._lock = threading.Lock()

    def is_locked(self, now_seconds: int | None = None) -> bool:
        now = int(time.time()) if now_seconds is None else now_seconds
        with self._lock:
            while self._failures and now - self._failures[0] >= self.window_seconds:
                self._failures.popleft()
            return len(self._failures) >= self.max_failures

    def record_failure(self, now_seconds: int | None = None) -> None:
        now = int(time.time()) if now_seconds is None else now_seconds
        with self._lock:
            self._failures.append(now)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()


# ---------------- ذخیره‌گاه پیکربندی احراز (فایل محلی ۰۶۰۰) ----------------


class AuthStore:
    """پیکربندی ورود داشبورد: هش رمز، کلید TOTP (اختیاری)، کلید امضای نشست."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> dict[str, Any] | None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except (FileNotFoundError, OSError):
            return None
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
            return None
        except json.JSONDecodeError:
            return None

    def _write(self, record: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            return self._read()

    def save(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._write(record)
        return record

    def set_password(self, password: str) -> dict[str, Any]:
        record = self.load() or {}
        record["password"] = hash_password(password)
        record.setdefault("sessionSecret", new_session_secret())
        record["createdAt"] = int(time.time() * 1000)
        return self.save(record)

    def set_totp_secret(self, secret: str | None) -> dict[str, Any]:
        record = self.load() or {}
        record["totpSecret"] = secret
        record.setdefault("sessionSecret", new_session_secret())
        return self.save(record)

    def session_secret(self) -> str:
        """کلید امضای نشست — اگر نبود می‌سازد (تولید یک‌بار، همهٔ پردازش‌ها همان)."""
        with self._lock:
            record = self._read()
            if record and record.get("sessionSecret"):
                return str(record["sessionSecret"])
            secret = new_session_secret()
            record = record or {}
            record["sessionSecret"] = secret
            self._write(record)
            return secret


def resolve_password_from_env() -> str | None:
    """رمز از متغیر محیطی (اولویت بالاتر از فایل — همان قاعدهٔ کلیدها)."""
    value = os.environ.get("OKEX_DASHBOARD_PASSWORD", "").strip()
    return value or None
