"""کلاینت LLM سازگار با OpenAI (chat/completions) + شبیه‌ساز حالت نمایشی.

قواعد امنیتی:
- کلید سرویس فقط از متغیر محیطی OKEX_LLM_API_KEY خوانده می‌شود؛ هرگز لاگ، ذخیره یا
  بازگردانده نمی‌شود و به هیچ پرامپت یا خروجی گزارشی اضافه نمی‌شود.
- هیچ SDK خارجی لازم نیست؛ فقط httpx (سازگار با هر سرویس سازگار با OpenAI:
  OpenAI، OpenRouter، سرور محلی Ollama/vLLM و…).
"""

from __future__ import annotations

import json
import re
import zlib
from typing import Any, Protocol

import httpx

from ..common import OkexError


class LLMError(OkexError):
    """خطای پایهٔ ارتباط با سرویس مدل زبانی."""


class LLMConfigError(LLMError):
    """کلید یا پیکربندی سرویس LLM نامعتبر/ناقص است."""


class LLMResponseError(LLMError):
    """پاسخ سرویس LLM قابل تفسیر نبود."""


class LLMClient(Protocol):
    """حداقل رابط مورد نیاز خط لولهٔ عامل‌ها."""

    model: str
    base_url: str

    def complete(self, system: str, user: str) -> str:
        """یک درخواست تک‌مرحله‌ای: پیام سیستم + پیام کاربر → متن پاسخ."""
        ...


def extract_json(text: str) -> dict[str, Any]:
    """استخراج نخستین شیء JSON از پاسخ مدل (با تحمل بلوک‌های ```json و متن اضافه)."""
    if not text or not text.strip():
        raise LLMResponseError("پاسخ مدل خالی بود")
    cleaned = text.strip()
    candidates: list[str] = []
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)(?:```|$)", cleaned)
    if fence:
        candidates.append(fence.group(1))
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        candidates.append(cleaned[start : end + 1])
    candidates.append(cleaned)
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict):
            return obj
    raise LLMResponseError("شیء JSON معتبری در پاسخ مدل یافت نشد")


class OpenAICompatibleClient:
    """کلاینت chat/completions سازگار با OpenAI (کلید فقط از متغیر محیطی — از config)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 60.0,
        max_tokens: int = 1600,
        temperature: float = 0.2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise LLMConfigError("کلید LLM تنظیم نشده است (متغیر محیطی OKEX_LLM_API_KEY)")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._api_key = api_key  # فقط در حافظهٔ همین نمونه؛ هرگز لاگ/ذخیره نمی‌شود
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._http = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 15.0)),
            transport=transport,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )

    def close(self) -> None:
        self._http.close()

    def complete(self, system: str, user: str) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
        }
        try:
            response = self._http.post("/chat/completions", json=payload)
        except httpx.TransportError as exc:
            raise LLMError(f"خطای شبکه در ارتباط با سرویس LLM: {exc}") from exc
        if response.status_code in (401, 403):
            raise LLMConfigError(
                f"کلید LLM نامعتبر است یا دسترسی ندارد (HTTP {response.status_code})"
            )
        if response.status_code == 429:
            raise LLMError("محدودیت نرخ سرویس LLM؛ کمی بعد دوباره تلاش کنید")
        if response.status_code >= 400:
            snippet = (response.text or "")[:200]
            raise LLMError(f"خطای سرویس LLM (HTTP {response.status_code}): {snippet}")
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMResponseError("پاسخ سرویس LLM، JSON معتبر نبود") from exc
        content = self._extract_content(data)
        if not content.strip():
            raise LLMResponseError("متن پاسخ سرویس LLM خالی بود")
        return content

    @staticmethod
    def _extract_content(data: Any) -> str:
        try:
            content = data["choices"][0]["message"]["content"]
        except (LookupError, TypeError):
            raise LLMResponseError(
                f"ساختار پاسخ سرویس LLM انتظار نمی‌رفت: {str(data)[:200]}"
            ) from None
        return content if isinstance(content, str) else str(content)


# ---------------- شبیه‌ساز حالت نمایشی ----------------
# متن‌های ثابت و قطعی برای پیش‌نمایش رابط کاربری جایی که سرویس LLM واقعی وجود ندارد.
# این خروجی‌ها تحلیل واقعی نیستند و در UI با بنر هشدار مشخص می‌شوند.
_MOCK_AGENT_TEMPLATES: tuple[str, ...] = (
    '{"summary":"نماد «SYMBOL» در ساختار فعلی نشان‌دهندهٔ ادامهٔ نوسان محدوده‌ای است؛ '
    'قیمت بین میانگین‌های متحرک نوسان می‌کند و مومنتوم کوتاه‌مدت خنثی است.",'
    '"signals":[{"direction":"neutral","text":"محدوده‌ای بودن قیمت حول میانگین‌ها","strength":"moderate"},'
    '{"direction":"bullish","text":"حفظ کف اخیر در چند بسته‌شدن متوالی","strength":"weak"}],'
    '"risks":["شکست کف اخیر می‌تواند روند را نزولی کند","حجم معاملات در سقف محدوده کاهشی است"],'
    '"confidence":58,"key_levels":{"supports":["100.0","95.0"],"resistances":["110.0","115.0"]}}',
    '{"summary":"در «SYMBOL» فشار خرید در دفتر سفارش اندکی بیشتر از فشار فروش است اما اسپرد '
    'طبیعی است و نشانهٔ قطعی‌ای برای جهت‌گیری وجود ندارد.",'
    '"signals":[{"direction":"bullish","text":"عدم توازن اندک به نفع خریداران در عمق بازار","strength":"weak"},'
    '{"direction":"bearish","text":"فروش‌های تهاجمی پراکنده در معاملات اخیر","strength":"weak"}],'
    '"risks":["نقدشوندگی در سطوح دورتر قیمت کم است","احتمال پالس‌های کوتاه‌مدت قیمتی"],'
    '"confidence":54,"key_levels":{"supports":["99.0"],"resistances":["112.0"]}}',
    '{"summary":"پروفایل ریسک «SYMBOL» متوسط ارزیابی می‌شود؛ نوسان محقق‌شدهٔ اخیر نسبت به میانگین '
    'بلندمدت بالا نیست اما نقطهٔ ابطال سناریو باید پیش از هر تصمیم مشخص شود.",'
    '"signals":[{"direction":"neutral","text":"نوسان در محدودهٔ معمول تاریخی","strength":"moderate"},'
    '{"direction":"bearish","text":"رویدادهای خبری می‌توانند نوسان را ناگهان افزایش دهند","strength":"moderate"}],'
    '"risks":["جهش ناگهانی نوسان (ATR)","حجم موقعیت باید بر اساس تحمل زیان تعیین شود"],'
    '"confidence":60,"key_levels":{"supports":["100.0"],"resistances":["110.0"]}}',
)

_MOCK_REPORT_TEMPLATE = """# گزارش تحلیل عمیق «SYMBOL»

> ⚠️ **حالت نمایشی:** این گزارش توسط «شبیه‌ساز LLM» تولید شده و تحلیل واقعی نیست.
> روی سیستم خودتان با تنظیم `OKEX_LLM_API_KEY` گزارش واقعی بگیرید.

## خلاصهٔ اجرایی
سه عامل تخصصی روی «SYMBOL» بررسی شدند؛ تصویر کلی خنثی با تمایل ملایم به تثبیت است.
هیچ‌کدام از عامل‌ها سیگنال قطعی جهت‌دار نیافته‌اند و تأکید بر مدیریت ریسک است.

## تحلیل تکنیکال
ساختار قیمت در محدوده‌ای بین میانگین‌های متحرک نوسان می‌کند؛ مومنتوم کوتاه‌مدت خنثی است و
شکست سطوح اخیر مسیر کوتاه‌مدت را مشخص خواهد کرد.

## جریان سفارش و ساختار بازار
عدم توازن دفتر سفارش اندک است؛ اسپرد طبیعی و عمق بازار در سطوح اول قابل قبول ارزیابی می‌شود.

## ریسک و مدیریت سرمایه
نوسان محقق‌شده در محدودهٔ معمول است؛ تعیین نقطهٔ ابطال و حجم موقعیت بر اساس تحمل زیان،
پیش از هر تصمیمی ضروری است.

## هشدارها
- این گزارش توصیهٔ معاملاتی نیست و فقط جنبهٔ آموزشی/تحلیلی دارد.
"""


class MockLLMClient:
    """شبیه‌ساز LLM برای حالت نمایشی (OKEX_DEMO=1) — پاسخ‌های قطعی و ساختگی."""

    model = "mock-analyst"
    base_url = "mock://local-demo"

    def complete(self, system: str, user: str) -> str:
        symbol = "BTC-USDT"
        match = re.search(r"نماد:\s*([A-Za-z0-9-]+)", user)
        if match:
            symbol = match.group(1).upper()
        if "گزارش نهایی" in system:
            return _MOCK_REPORT_TEMPLATE.replace("«SYMBOL»", symbol).replace("SYMBOL", symbol)
        template = _MOCK_AGENT_TEMPLATES[
            zlib.crc32(system.encode("utf-8")) % len(_MOCK_AGENT_TEMPLATES)
        ]
        return template.replace("«SYMBOL»", symbol).replace("SYMBOL", symbol)
