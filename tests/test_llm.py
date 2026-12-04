import json
from typing import Any

import httpx
import pytest

from app.llm.client import (
    LLMConfigError,
    LLMError,
    LLMResponseError,
    MockLLMClient,
    OpenAICompatibleClient,
    extract_json,
)


def make_llm(routes: dict[str, Any], **kwargs: Any) -> OpenAICompatibleClient:
    defaults: dict[str, Any] = dict(
        base_url="https://llm.test/v1", api_key="test-key-123", model="test-model"
    )
    defaults.update(kwargs)
    return OpenAICompatibleClient(transport=_Routes(routes), **defaults)


class _Routes(httpx.BaseTransport):
    def __init__(self, routes: dict[str, tuple[int, dict[str, Any]] | dict[str, Any]]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        target = self.routes.get(request.url.path)
        if target is None:
            return httpx.Response(404, json={"error": {"message": "not found"}})
        if isinstance(target, tuple):
            status, payload = target
            return httpx.Response(status, json=payload)
        return httpx.Response(200, json=target)


def chat_response(content: str) -> dict[str, Any]:
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


def test_complete_success_and_payload():
    routes = {"/v1/chat/completions": chat_response("سلام، پاسخ مدل")}
    llm = make_llm(routes)
    out = llm.complete(system="sys", user="usr")
    assert out == "سلام، پاسخ مدل"
    assert llm.model == "test-model"


def test_auth_header_and_model_sent():
    captured: dict[str, Any] = {}

    class Capture(_Routes):
        def handle_request(self, request: httpx.Request) -> httpx.Response:  # noqa: ARG002
            captured["auth"] = request.headers.get("authorization")
            captured["path"] = request.url.path
            captured["body"] = request.read().decode("utf-8")
            return httpx.Response(200, json=chat_response("ok"))

    llm = OpenAICompatibleClient(
        base_url="https://llm.test/v1", api_key="secret-abc", model="m1", transport=Capture({})
    )
    assert llm.complete("s", "u") == "ok"
    assert captured["auth"] == "Bearer secret-abc"
    assert captured["path"] == "/v1/chat/completions"
    assert '"model"' in captured["body"]
    assert "secret-abc" not in captured["body"]  # کلید فقط در هدر، نه در بدنه


def test_invalid_key_401():
    llm = make_llm({"/v1/chat/completions": (401, {"error": {"message": "bad key"}})})
    with pytest.raises(LLMConfigError):
        llm.complete("s", "u")


def test_rate_limit_429():
    llm = make_llm({"/v1/chat/completions": (429, {"error": {"message": "slow down"}})})
    with pytest.raises(LLMError):
        llm.complete("s", "u")


def test_server_error_500():
    llm = make_llm({"/v1/chat/completions": (500, {"error": {"message": "boom"}})})
    with pytest.raises(LLMError):
        llm.complete("s", "u")


def test_missing_choices():
    llm = make_llm({"/v1/chat/completions": {"unexpected": True}})
    with pytest.raises(LLMResponseError):
        llm.complete("s", "u")


def test_transport_error_maps_to_llm_error():
    class Down(httpx.BaseTransport):
        def handle_request(self, request):  # noqa: ARG002
            raise httpx.ConnectError("no route")

    llm = OpenAICompatibleClient(
        base_url="https://llm.test/v1", api_key="k", model="m", transport=Down()
    )
    with pytest.raises(LLMError):
        llm.complete("s", "u")


def test_no_api_key_raises_config_error():
    with pytest.raises(LLMConfigError):
        OpenAICompatibleClient(base_url="https://llm.test/v1", api_key="", model="m")


@pytest.mark.parametrize(
    "raw",
    [
        '{"a": 1}',
        '```json\n{"a": 1}\n```',
        'متن اضافه قبل\n{"a": 1, "b": {"c": 2}}\nمتن اضافه بعد',
        '```json\n{"a": 1}',  # بلوک بسته‌نشده
    ],
)
def test_extract_json_variants(raw):
    assert extract_json(raw) == {"a": 1} or extract_json(raw)["a"] == 1


def test_extract_json_invalid():
    with pytest.raises(LLMResponseError):
        extract_json("هیچ JSONی اینجا نیست")


def test_extract_json_empty():
    with pytest.raises(LLMResponseError):
        extract_json("   ")


def test_mock_client_deterministic_and_fresh():
    mock = MockLLMClient()
    user = "نماد: ETH-USDT\nدادهٔ بازار"
    first = mock.complete(system="تحلیل‌گر تکنیکال — JSON برگردان", user=user)
    second = mock.complete(system="تحلیل‌گر تکنیکال — JSON برگردان", user=user)
    assert first == second  # قطعی
    data = json.loads(first)
    assert data["summary"] and "ETH-USDT" in data["summary"]
    report = mock.complete(system="گزارش نهایی Markdown بنویس", user=user)
    assert "گزارش تحلیل عمیق" in report and "ETH-USDT" in report
