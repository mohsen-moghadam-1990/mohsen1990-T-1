"""دریافت کلیدهای API از کاربر در زمان اجرا (ترمینال) — ذخیره در فایل محلی gitignore-شده.

اجرای روی سیستم خودتان:
    python -m tools.setup_keys

- کلیدها فقط در فایل محلی (پیش‌فرض data/keys.json با دسترسی ۰۶۰۰) ذخیره می‌شوند؛
  هرگز در مخزن، لاگ یا خروجی نمایش داده نمی‌شوند.
- کلید صرافی را از https://ok-ex.io/setting/account/api-key بسازید (حداقل یک IP مجاز).
- کلید OpenRouter را از https://openrouter.ai/keys بگیرید.
- جایگزین: متغیرهای محیطی OKEX_EXCHANGE_API_KEY / OKEX_EXCHANGE_API_SECRET / OKEX_LLM_API_KEY
  که اولویت بالاتری دارند.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from app.config import load_settings
from app.keys import KEY_EXCHANGE_API, KEY_EXCHANGE_SECRET, KEY_LLM, RuntimeKeyStore


def main() -> int:
    """دریافت کلیدها از ورودی پنهان کاربر و ذخیره در فایل محلی."""
    parser = argparse.ArgumentParser(
        description="دریافت کلیدهای API در زمان اجرا (فایل محلی، خارج از مخزن)"
    )
    parser.add_argument(
        "--path", default=None, help="مسیر فایل کلیدها (پیش‌فرض از تنظیمات: data/keys.json)"
    )
    args = parser.parse_args()

    settings = load_settings()
    store = RuntimeKeyStore(args.path or settings.keys_path)

    print(
        "🔑 دریافت کلیدها در زمان اجرا — مقدارها در ورودی پنهان (getpass) و در فایل محلی ذخیره می‌شوند."
    )
    print(f"فایل: {store.path}  (gitignore شده؛ هرگز کامیت نشود)\n")
    values: dict[str, str] = {}
    for which, title, source in (
        (KEY_LLM, "کلید OpenRouter (برای تحلیل LLM)", "https://openrouter.ai/keys"),
        (KEY_EXCHANGE_API, "کلید API صرافی اوکی‌اکسچنج", "https://ok-ex.io/setting/account/api-key"),
        (KEY_EXCHANGE_SECRET, "رمز (Secret) صرافی", "همان صفحهٔ کلید صرافی"),
    ):
        existing, source_used = store.resolve(which)
        if source_used == "env":
            print(f"{title}: از متغیر محیطی تنظیم شده — از ورودی صرف‌نظر شد.")
            continue
        hint = f" [{source}]" if source else ""
        answer = getpass.getpass(f"{title}{hint} (خالی = بدون تغییر): ").strip()
        if answer:
            values[which] = answer
    if not values:
        print("تغییری ذخیره نشد.")
        return 0
    store.save(values)
    print("\n✅ ذخیره شد. وضعیت (پوشیده):")
    for which, row in store.status().items():
        print(
            f"  {which}: {'✅ ' + str(row['masked']) if row['set'] else '— تنظیم نشده'} ({row['source']})"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
