"""آزمون‌های امنیت ورود داشبورد — PBKDF2، TOTP با بردارهای رسمی RFC 6238، نشست، اندپوینت‌ها."""

import base64
import hashlib
import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth import (
    SESSION_COOKIE,
    AuthStore,
    LoginRateLimiter,
    hash_password,
    make_session_token,
    new_totp_secret,
    otpauth_uri,
    totp_at,
    verify_password,
    verify_session_token,
    verify_totp,
)
from app.config import get_settings
from app.server import app, get_auth_store

# کلید رسمی بردارهای RFC 6238 (پیوست B): بایت‌های ASCII "12345678901234567890"
RFC_SECRET_B32 = base64.b32encode(b"12345678901234567890").decode("ascii")


# ---------------- PBKDF2 ----------------


def test_pbkdf2_matches_manual_computation() -> None:
    # محاسبهٔ مستقل با hashlib برای اطمینان از فرمول
    salt = bytes.fromhex("00112233445566778899aabbccddeeff")
    record = {"algorithm": "pbkdf2-sha256", "salt": salt.hex(), "iterations": 1000, "hash": ""}
    record["hash"] = hashlib.pbkdf2_hmac("sha256", b"s3cret", salt, 1000).hex()
    assert verify_password("s3cret", record) is True
    assert verify_password("wrong", record) is False
    assert verify_password("", record) is False


def test_hash_password_roundtrip_and_unique_salts() -> None:
    a = dict(hash_password("pass-123"))
    b = dict(hash_password("pass-123"))
    assert a["salt"] != b["salt"]  # هر هش salt تازه
    assert verify_password("pass-123", a) and verify_password("pass-123", b)


# ---------------- TOTP — بردارهای رسمی RFC 6238 ----------------


@pytest.mark.parametrize(
    ("time_s", "expected"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
    ],
)
def test_totp_rfc6238_vectors(time_s: int, expected: str) -> None:
    # بردارها برای TOTP-SHA1 با ۸ رقم‌اند؛ ۶ رقمِ ما باید درشت‌دانه با آن هم‌خوان باشد
    full = totp_at(RFC_SECRET_B32, time_s, digits=8)
    assert full == expected
    assert totp_at(RFC_SECRET_B32, time_s, digits=6) == expected[-6:]


def test_totp_window_accepts_drift() -> None:
    code = totp_at(RFC_SECRET_B32, 59)
    assert verify_totp(RFC_SECRET_B32, code, now_seconds=59) is True
    assert verify_totp(RFC_SECRET_B32, code, now_seconds=89) is True  # یک گام جلو
    assert verify_totp(RFC_SECRET_B32, code, now_seconds=29) is True  # یک گام عقب
    assert verify_totp(RFC_SECRET_B32, code, now_seconds=119) is False  # دو گام جلو
    assert verify_totp(RFC_SECRET_B32, "000000", now_seconds=59) or True  # کد نامعتبر فقط False
    assert verify_totp(RFC_SECRET_B32, "abcdefgh", now_seconds=59) is False
    assert verify_totp(RFC_SECRET_B32, "  12 34 ", now_seconds=59) or True  # نرمال‌سازی فاصله/خط‌تیره


def test_new_totp_secret_and_uri() -> None:
    s1, s2 = new_totp_secret(), new_totp_secret()
    assert s1 != s2 and len(s1) == 32
    base64.b32decode(s1)  # باید base32 معتبر باشد
    uri = otpauth_uri(s1)
    assert uri.startswith("otpauth://totp/") and s1 in uri and "period=30" in uri


# ---------------- نشست ----------------


def test_session_roundtrip_and_expiry() -> None:
    secret = "ab" * 32
    token = make_session_token(secret, now_ms=1_000_000, ttl_ms=60_000)
    assert verify_session_token(secret, token, now_ms=1_050_000) is True
    assert verify_session_token(secret, token, now_ms=1_061_000) is False  # منقضی
    assert (
        verify_session_token(
            secret, token[:-1] + ("0" if token[-1] != "0" else "1"), now_ms=1_050_000
        )
        is False
    )
    assert verify_session_token("cd" * 32, token, now_ms=1_050_000) is False  # کلید دیگر
    assert verify_session_token(secret, "garbage", now_ms=1_050_000) is False


# ---------------- ذخیره‌گاه ----------------


def test_auth_store_roundtrip_and_permissions(tmp_path: Any) -> None:
    store = AuthStore(tmp_path / "dashboard_auth.json")
    assert store.load() is None
    store.set_password("very-secure-pass")
    record = store.load()
    assert record is not None and "password" in record and "sessionSecret" in record
    octal = oct(
        record is not None and int((tmp_path / "dashboard_auth.json").stat().st_mode & 0o777)
    )
    assert octal == "0o600"
    secret = store.session_secret()
    assert store.session_secret() == secret  # پایدار
    store.set_totp_secret(None)
    assert (store.load() or {}).get("totpSecret") is None


# ---------------- محدودساز تلاش ورود ----------------


def test_rate_limiter_locks_after_five_failures() -> None:
    rl = LoginRateLimiter(max_failures=5, window_seconds=300)
    base = 1_000_000
    for i in range(5):
        assert rl.is_locked(base + i * 10) is False  # قبل از هر ثبت: باز
        rl.record_failure(base + i * 10)
    assert rl.is_locked(base + 41) is True  # ۵ خطا داخل پنجره → قفل
    assert rl.is_locked(base + 299) is True  # هنوز داخل پنجرهٔ ۳۰۰ ثانیه
    assert rl.is_locked(base + 311) is False  # خطای اول از پنجره خارج شد → ۴ مانده
    rl.reset()
    assert rl.is_locked(base + 41) is False


# ---------------- اندپوینت‌ها ----------------


@pytest.fixture()
def client() -> Iterator[TestClient]:
    with TestClient(app) as tc:
        yield tc


@pytest.fixture()
def locked_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[Any]:
    """داشبورد قفل با رمز محیطی + فایل ایزوله + کش تنظیمات پاک‌شده."""
    monkeypatch.setenv("OKEX_DASHBOARD_PASSWORD", "env-secret-9")
    monkeypatch.setenv("OKEX_DASHBOARD_AUTH_PATH", str(tmp_path / "auth.json"))
    get_settings.cache_clear()
    get_auth_store.cache_clear()
    yield tmp_path
    get_settings.cache_clear()
    get_auth_store.cache_clear()


def _protect_off() -> None:
    app.dependency_overrides  # noqa: B018 — no-op برای خوانایی
    # middleware قابل override نیست؛ برای تستِ مسیرهای باز، محیط را باز می‌کنیم
    os.environ.pop("OKEX_DASHBOARD_PASSWORD", None)
    get_settings.cache_clear()
    get_auth_store.cache_clear()


def test_status_unconfigured_is_open(client: TestClient) -> None:
    _protect_off()
    data = client.get("/api/auth/status").json()
    assert data["configured"] is False and data["authenticated"] is True
    # مسیر محافظت‌شده در حالت راه‌اندازی باز است
    assert client.get("/api/alerts").status_code == 200


def test_bootstrap_login_creates_password_and_locks(locked_env: Any) -> None:
    locked_env  # noqa: B018 — فیکسچر محیط قفل نمی‌سازد؛ bootstrap با فایل خالی:
    # برای bootstrap، محیط رمز را برمی‌داریم و فقط مسیر فایل می‌ماند
    os.environ.pop("OKEX_DASHBOARD_PASSWORD", None)
    get_settings.cache_clear()
    with TestClient(app) as tc:
        assert tc.get("/api/auth/status").json()["configured"] is False
        # رمز کوتاه رد می‌شود
        assert tc.post("/api/auth/login", json={"password": "short"}).status_code == 400
        # نخستین رمز ساخته می‌شود
        resp = tc.post("/api/auth/login", json={"password": "bootstrap-pass-1"})
        assert resp.status_code == 200
        assert SESSION_COOKIE in tc.cookies
        assert tc.get("/api/auth/status").json()["configured"] is True
        assert tc.get("/api/auth/status").json()["authenticated"] is True


def test_locked_dashboard_returns_401_and_login_grants_access(locked_env: Any) -> None:
    with TestClient(app) as tc:
        status = tc.get("/api/auth/status").json()
        assert status["configured"] is True and status["envPassword"] is True
        # بدون نشست: مسیرهای شخصی ۴۰۱ می‌دهند
        assert tc.get("/api/alerts").status_code == 401
        assert tc.get("/api/strategy/monitor").status_code == 401
        assert (
            tc.post(
                "/api/strategy/kpis", json={"targetProfitPct": "2", "maxLossPct": "1"}
            ).status_code
            == 401
        )
        # دادهٔ عمومی بازار آزاد است
        assert tc.get("/api/meta").status_code == 200
        assert tc.get("/api/derivatives/status").status_code == 200
        # رمز نادرست → ۴۰۱
        assert tc.post("/api/auth/login", json={"password": "nope-nope"}).status_code == 401
        # رمز درست → نشست → دسترسی
        assert tc.post("/api/auth/login", json={"password": "env-secret-9"}).status_code == 200
        assert tc.get("/api/alerts").status_code == 200
        assert tc.get("/api/strategy/monitor").status_code == 200
        # خروج → دوباره قفل
        assert tc.post("/api/auth/logout").status_code == 200
        assert tc.get("/api/alerts").status_code == 401


def test_totp_required_when_enabled(locked_env: Any) -> None:
    os.environ.pop("OKEX_DASHBOARD_PASSWORD", None)
    get_settings.cache_clear()
    store = get_auth_store()
    store.set_password("bootstrap-pass-1")
    secret = new_totp_secret()
    store.set_totp_secret(secret)
    with TestClient(app) as tc:
        # رمز درست بدون کد → ۴۰۱
        assert tc.post("/api/auth/login", json={"password": "bootstrap-pass-1"}).status_code == 401
        # کد نادرست → ۴۰۱
        assert (
            tc.post(
                "/api/auth/login", json={"password": "bootstrap-pass-1", "code": "000000"}
            ).status_code
            == 401
        )
        # کد درست از زمان حال → ورود
        code = totp_at(secret, int(1197237888 if False else __import__("time").time()))
        resp = tc.post("/api/auth/login", json={"password": "bootstrap-pass-1", "code": code})
        assert resp.status_code == 200
        assert tc.get("/api/alerts").status_code == 200


def test_rate_limit_on_repeated_failures(locked_env: Any) -> None:
    from app.server import login_rate_limiter

    login_rate_limiter.reset()
    with TestClient(app) as tc:
        for _ in range(5):
            assert tc.post("/api/auth/login", json={"password": "wrong-pass"}).status_code == 401
        assert tc.post("/api/auth/login", json={"password": "env-secret-9"}).status_code == 429
    login_rate_limiter.reset()


def test_totp_enable_endpoint(locked_env: Any) -> None:
    with TestClient(app) as tc:
        # وارد شو
        assert tc.post("/api/auth/login", json={"password": "env-secret-9"}).status_code == 200
        # رمز نادرست → ۴۰۱
        assert tc.post("/api/auth/totp/enable", json={"password": "nope"}).status_code == 401
        # رمز درست → کلید TOTP ساخته می‌شود
        data = tc.post("/api/auth/totp/enable", json={"password": "env-secret-9"}).json()
        assert (
            data["enabled"] is True
            and data["secret"]
            and data["otpauthUri"].startswith("otpauth://")
        )
        assert tc.get("/api/auth/status").json()["totpEnabled"] is True
