"""بررسی زندهٔ اتصال فقط‌خواندنی به اوکی‌اکسچنج (sapi.ok-ex.io).

این اسکریپت را روی سیستمی اجرا کنید که به صرافی دسترسی دارد:
    python -m tools.live_check
    python -m tools.live_check --symbol ETH-USDT --interval 4h

هیچ کلید API لازم نیست و هیچ سفارشی ارسال نمی‌شود — فقط GET به مسیرهای عمومی.
"""

from __future__ import annotations

import argparse
import sys

from app.client import BASE_URL, INTERVALS, OkexClient
from app.common import OkexError


def _fail(msg: str) -> None:
    print(f"  ❌ {msg}")


def main() -> int:
    parser = argparse.ArgumentParser(description="بررسی فقط‌خواندنی اتصال به اوکی‌اکسچنج")
    parser.add_argument(
        "--symbol", default="BTC-USDT", help="نماد برای آزمون جزئیات (پیش‌فرض BTC-USDT)"
    )
    parser.add_argument("--interval", default="1h", choices=INTERVALS)
    args = parser.parse_args()

    print(f"مبنا: {BASE_URL} — حالت: فقط‌خواندنی، بدون کلید API\n")
    ok = True
    try:
        with OkexClient() as client:
            try:
                pairs = client.pairs()
                sample = ", ".join(p.symbol for p in pairs[:6])
                print(f"✅ pairs: {len(pairs)} جفت‌ارز (نمونه: {sample} …)")
            except OkexError as exc:
                ok = False
                _fail(f"pairs: {exc}")

            try:
                tickers = client.tickers()
                top = sorted(tickers, key=lambda t: float(t.quote_volume or 0), reverse=True)[:5]
                print("✅ tickers — پرمجامع‌ترین‌ها:")
                for t in top:
                    print(
                        f"     {t.symbol:<12} آخر={t.last_price}  تغییر۲۴ساعت={t.price_change_percent}٪"
                    )
            except OkexError as exc:
                ok = False
                _fail(f"tickers: {exc}")

            try:
                t = client.ticker(args.symbol)
                print(
                    f"✅ ticker {t.symbol}: آخر={t.last_price} سقف={t.high_price} کف={t.low_price}"
                )
            except OkexError as exc:
                ok = False
                _fail(f"ticker {args.symbol}: {exc}")

            try:
                book = client.order_book(args.symbol, 10)
                print(
                    f"✅ book {args.symbol}: بهترین خرید={book.best_bid} بهترین فروش={book.best_ask} اسپرد={book.spread}"
                )
            except OkexError as exc:
                ok = False
                _fail(f"book {args.symbol}: {exc}")

            try:
                trades = client.recent_trades(args.symbol, 5)
                last_price = trades[0].price if trades else "—"
                print(f"✅ trades: {len(trades)} معاملهٔ آخر (آخرین قیمت: {last_price})")
            except OkexError as exc:
                ok = False
                _fail(f"trades {args.symbol}: {exc}")

            try:
                candles = client.candles(args.symbol, args.interval, 100)
                last_close = candles[-1].close if candles else "—"
                print(
                    f"✅ candles {args.interval}: {len(candles)} میله؛ آخرین بسته‌شدن: {last_close}"
                )
            except OkexError as exc:
                ok = False
                _fail(f"candles {args.symbol}: {exc}")
    except OkexError as exc:
        ok = False
        _fail(f"اتصال به {BASE_URL} برقرار نشد: {exc}")
        print("   راهنما: این بررسی را روی سیستمی اجرا کنید که به sapi.ok-ex.io دسترسی دارد.")

    print()
    if ok:
        print("🎉 اتصال فقط‌خواندنی سالم است. برای داشبورد:  uvicorn app.server:app --port 8000")
        return 0
    print("⚠️ بخشی از بررسی‌ها ناموفق بود؛ جزئیات بالا را ببینید.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
