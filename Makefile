# ابزارهای توسعهٔ پروژهٔ تحلیل اوکی‌اکسچنج — اجرا: make help

.PHONY: help install test lint format typecheck check run run-demo live-check deep

SYM ?= BTC-USDT
INT ?= 1h

help:
	@echo "install     نصب وابستگی‌های اصلی و توسعه"
	@echo "test        اجرای آزمون‌ها (pytest)"
	@echo "lint        بررسی سبک کد (ruff check + ruff format --check)"
	@echo "format      اصلاح خودکار سبک کد (ruff)"
	@echo "typecheck   بررسی نوع‌ها (mypy strict)"
	@echo "check       lint + typecheck + test (همان کاری که CI می‌کند)"
	@echo "run         اجرای داشبورد با دادهٔ واقعی (پورت ۸۰۰۰)"
	@echo "run-demo    اجرای داشبورد در حالت نمایشی (OKEX_DEMO=1)"
	@echo "live-check  بررسی زندهٔ اتصال فقط‌خواندنی به صرافی"
	@echo "deep        گزارش تحلیل عمیق: make deep SYM=BTC-USDT INT=4h"

install:
	pip install -r requirements.txt -r requirements-dev.txt

test:
	pytest -q

lint:
	ruff check .
	ruff format --check .

format:
	ruff format .
	ruff check --fix .

typecheck:
	mypy app tools tests

check: lint typecheck test

run:
	uvicorn app.server:app --host 0.0.0.0 --port 8000

run-demo:
	OKEX_DEMO=1 uvicorn app.server:app --port 8000

live-check:
	python -m tools.live_check

deep:
	python -m tools.deep_report $(SYM) --interval $(INT)
