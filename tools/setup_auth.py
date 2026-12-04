"""راه‌اندازی امنیت داشبورد از خط فرمان — همان قواعد امنیتی کلیدها (فایل محلی ۰۶۰۰).

مصالح استفاده‌شده استاندارد است: هش رمز با PBKDF2-HMAC-SHA256، دومرحله‌ای با
TOTP مطابق RFC 6238 (در آزمون‌ها با بردارهای رسمی RFC راستی‌آزمایی شده) و نشست
امضاشدهٔ HMAC-SHA256. الگو از نمونهٔ واقعی بررسی‌شدهٔ همین ایده گرفته شده است.

نمونه:
    python tools/setup_auth.py set-password
    python tools/setup_auth.py enable-totp
    python tools/setup_auth.py status
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.auth import (  # noqa: E402
    MIN_PASSWORD_LEN,
    AuthStore,
    new_totp_secret,
    otpauth_uri,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="راه‌اندازی امنیت داشبورد اوکی‌اکسچنج")
    parser.add_argument(
        "--path",
        default=None,
        help="مسیر فایل پیکربندی (پیش‌فرض: مقدار OKEX_DASHBOARD_AUTH_PATH یا data/dashboard_auth.json)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("set-password", help="ساخت/تغییر رمز داشبورد (به‌صورت امن از ورودی پنهان)")
    sub.add_parser("enable-totp", help="فعال‌سازی دومرحله‌ای TOTP — کلید یک‌بار چاپ می‌شود")
    sub.add_parser("disable-totp", help="غیرفعال‌سازی دومرحله‌ای")
    sub.add_parser("status", help="نمایش وضعیت فعلی")

    args = parser.parse_args()

    import os

    path = Path(
        args.path or os.environ.get("OKEX_DASHBOARD_AUTH_PATH", "") or "data/dashboard_auth.json"
    )
    store = AuthStore(path)

    if args.command == "set-password":
        first = getpass.getpass("رمز داشبورد (حداقل ۸ نویسه): ")
        if len(first) < MIN_PASSWORD_LEN:
            print(f"✗ رمز باید حداقل {MIN_PASSWORD_LEN} نویسه باشد")
            return 1
        second = getpass.getpass("تکرار رمز: ")
        if first != second:
            print("✗ دو رمز یکسان نیستند")
            return 1
        store.set_password(first)
        print(f"✅ رمز ذخیره شد ({path} با دسترسی ۰۶۰۰) — از این پس داشبورد قفل است")
        env_hint = os.environ.get("OKEX_DASHBOARD_PASSWORD", "").strip()
        if env_hint:
            print("ℹ متغیر محیطی OKEX_DASHBOARD_PASSWORD تنظیم شده است و اولویت دارد")
        return 0

    if args.command == "enable-totp":
        if not (store.load() or {}).get("password"):
            print("✗ ابتدا رمز را بسازید: python tools/setup_auth.py set-password")
            return 1
        secret = new_totp_secret()
        store.set_totp_secret(secret)
        print("✅ دومرحله‌ای فعال شد — این کلید دیگر نمایش داده نمی‌شود، همین حالا ثبت کنید:")
        print(f"    کلید base32: {secret}")
        print(f"    نشانی otpauth: {otpauth_uri(secret)}")
        return 0

    if args.command == "disable-totp":
        store.set_totp_secret(None)
        print("✅ دومرحله‌ای غیرفعال شد")
        return 0

    if args.command == "status":
        record = store.load()
        if not record:
            print("داشبورد قفل نیست (راه‌اندازی اولیه — نخستین «ساخت رمز» آن را قفل می‌کند)")
            return 0
        print(f"رمز: تنظیم شده ({path})")
        print(f"دومرحله‌ای TOTP: {'فعال' if record.get('totpSecret') else 'غیرفعال'}")
        env_hint = os.environ.get("OKEX_DASHBOARD_PASSWORD", "").strip()
        if env_hint:
            print("رمز محیطی OKEX_DASHBOARD_PASSWORD تنظیم شده است و اولویت دارد")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
