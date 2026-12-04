"""گزارش تحلیل عمیق یک نماد در خط فرمان — با عامل‌های LLM.

روی سیستم خودتان (با دسترسی به صرافی و سرویس LLM):

    export OKEX_LLM_API_KEY="..."        # فقط در محیط؛ هرگز در مخزن/اسکریپت
    export OKEX_LLM_MODEL="gpt-4o-mini"  # اختیاری
    python -m tools.deep_report BTC-USDT --interval 4h
    python -m tools.deep_report ETH-USDT --interval 1h --save reports

پیش‌نمایش بدون سرویس واقعی (شبیه‌ساز LLM + دادهٔ ساختگی):

    python -m tools.deep_report BTC-USDT --demo
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.agents.pipeline import run_deep_analysis
from app.client import INTERVALS, OkexClient
from app.config import load_settings
from app.demo import DemoProvider
from app.llm.client import LLMClient, MockLLMClient, OpenAICompatibleClient


def main() -> int:
    parser = argparse.ArgumentParser(description="گزارش تحلیل عمیق یک نماد با عامل‌های LLM")
    parser.add_argument("symbol", help="نماد مثل BTC-USDT")
    parser.add_argument("--interval", default="1h", choices=INTERVALS)
    parser.add_argument(
        "--candles", type=int, default=300, help="تعداد کندل برای snapshot (۵۰ تا ۵۰۰)"
    )
    parser.add_argument(
        "--demo", action="store_true", help="حالت نمایشی: دادهٔ ساختگی + شبیه‌ساز LLM"
    )
    parser.add_argument("--save", metavar="DIR", help="ذخیرهٔ گزارش در پوشهٔ داده‌شده (md + json)")
    args = parser.parse_args()

    settings = load_settings()
    provider = DemoProvider() if args.demo else OkexClient()
    llm: LLMClient
    if args.demo:
        llm = MockLLMClient()
        print("⚠️ حالت نمایشی: دادهٔ ساختگی + شبیه‌ساز LLM — خروجی تحلیل واقعی نیست.", file=sys.stderr)
    else:
        if not settings.llm_api_key:
            print(
                "خطا: کلید LLM تنظیم نشده است. متغیر محیطی OKEX_LLM_API_KEY را تنظیم کنید\n"
                "(کلید فقط از محیط خوانده می‌شود و هرگز در مخزن ذخیره نمی‌شود)، یا از --demo استفاده کنید.",
                file=sys.stderr,
            )
            return 2
        llm = OpenAICompatibleClient(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            timeout_seconds=settings.llm_timeout_seconds,
            max_tokens=settings.llm_max_tokens,
            temperature=settings.llm_temperature,
        )

    print("در حال اجرای ۳ عامل تخصصی و جمع‌بندی…", file=sys.stderr)
    report = run_deep_analysis(
        provider, llm, args.symbol, interval=args.interval, candles_limit=args.candles
    )

    failed = [f for f in report.findings if f.status != "ok"]
    if failed:
        print("⚠️ عامل‌های ناموفق: " + ", ".join(f.title for f in failed), file=sys.stderr)
    if report.report_status != "ok":
        print("⚠️ عامل جمع‌بندی در دسترس نبود؛ گزارش قاعده‌محور جایگزین ارائه شد.", file=sys.stderr)

    if args.save:
        out_dir = Path(args.save)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        safe_symbol = report.symbol.replace("-", "_")
        md_path = out_dir / f"{safe_symbol}_{report.interval}_{stamp}.md"
        json_path = out_dir / f"{safe_symbol}_{report.interval}_{stamp}.json"
        md_path.write_text(report.report_md, encoding="utf-8")
        json_path.write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"ذخیره شد: {md_path} و {json_path}", file=sys.stderr)

    print(report.report_md)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
