"""ذخیره‌گاه وضعیت شبیه‌سازی — فایل JSON محلی با نوشتن اتمی.

- مسیر پیش‌فرض: data/paper_state.json (داخل .gitignore؛ هرگز کامیت نمی‌شود)
- هیچ کلید یا اطلاعات حساسی در این وضعیت نیست — فقط موجودی مجازی و سفارش‌های کاغذی.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any, TypeVar

from .models import STATE_VERSION, Balance, PaperOrder

DEFAULT_STATE_PATH = Path("data/paper_state.json")

_T = TypeVar("_T")


class PaperStore:
    """ذخیره/بارگذاری اتمی وضعیت شبیه‌سازی با قفل نخ."""

    def __init__(self, path: Path | str = DEFAULT_STATE_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    # ------------- بارگذاری/ذخیره -------------
    def load(self) -> dict[str, Any]:
        """خواندن وضعیت؛ اگر فایل نبود وضعیت اولیه برمی‌گردد."""
        with self._lock:
            return self._load_unlocked()

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.path.exists():
            return {
                "version": STATE_VERSION,
                "balances": {},
                "orders": [],
                "counter": 0,
                "realizedPnl": {},
            }
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            # فایل خراب: از دادهٔ پشتیبان نسخهٔ قبلی استفاده کن (اگر هست) وگرنه از نو
            backup = self.path.with_suffix(".json.bak")
            if backup.exists():
                try:
                    data = json.loads(backup.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    data = None
            else:
                data = None
        if not isinstance(data, dict) or int(data.get("version", 0)) != STATE_VERSION:
            return {
                "version": STATE_VERSION,
                "balances": {},
                "orders": [],
                "counter": 0,
                "realizedPnl": {},
            }
        return data

    def save(self, state: dict[str, Any]) -> None:
        with self._lock:
            self._save_unlocked(state)

    def _save_unlocked(self, state: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        # نسخهٔ قبلی به‌عنوان پشتیبان نگه داشته می‌شود (بازیابی پس از خرابی)
        if self.path.exists():
            os.replace(self.path, self.path.with_suffix(".json.bak"))
        os.replace(tmp, self.path)

    # ------------- تراکنش‌های ساده -------------
    def mutate(self, fn: Callable[[dict[str, Any]], _T]) -> _T:
        """خواندن + تغییر + ذخیره، همه زیر یک قفل؛ خروجی همان خروجی تابع است."""
        with self._lock:
            state = self._load_unlocked()
            result = fn(state)
            self._save_unlocked(state)
            return result

    @staticmethod
    def balances_from_state(state: dict[str, Any]) -> dict[str, Balance]:
        out: dict[str, Balance] = {}
        for currency, row in (state.get("balances") or {}).items():
            out[str(currency)] = Balance(
                free=Decimal(str(row.get("free", "0"))), locked=Decimal(str(row.get("locked", "0")))
            )
        return out

    @staticmethod
    def orders_from_state(state: dict[str, Any]) -> list[PaperOrder]:
        return [PaperOrder.from_dict(o) for o in state.get("orders", [])]
