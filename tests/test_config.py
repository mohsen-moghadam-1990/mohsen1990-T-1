from app.config import load_settings

ENV_VARS = (
    "OKEX_BASE_URL",
    "OKEX_DEMO",
    "OKEX_TIMEOUT_SECONDS",
    "OKEX_MIN_REQUEST_INTERVAL",
    "OKEX_LLM_BASE_URL",
    "OKEX_LLM_API_KEY",
    "OKEX_LLM_MODEL",
    "OKEX_LLM_TIMEOUT_SECONDS",
    "OKEX_LLM_MAX_TOKENS",
    "OKEX_LLM_TEMPERATURE",
    "OKEX_KEYS_PATH",
    "OKEX_LIVE_AUDIT_PATH",
)


def test_defaults(monkeypatch):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    s = load_settings()
    assert s.base_url == "https://sapi.ok-ex.io"
    assert s.demo is False
    assert s.timeout_seconds == 15.0
    assert s.min_request_interval == 0.5
    assert s.llm_base_url == "https://openrouter.ai/api/v1"
    assert s.llm_api_key == ""
    assert s.llm_model == "openrouter/auto"
    assert s.llm_timeout_seconds == 60.0
    assert s.llm_max_tokens == 1600
    assert s.llm_temperature == 0.2


def test_llm_env_overrides(monkeypatch):
    monkeypatch.setenv("OKEX_LLM_BASE_URL", "http://localhost:11434/v1/")
    monkeypatch.setenv("OKEX_LLM_API_KEY", "  secret-key  ")
    monkeypatch.setenv("OKEX_LLM_MODEL", "llama3")
    monkeypatch.setenv("OKEX_LLM_MAX_TOKENS", "800")
    monkeypatch.setenv("OKEX_LLM_TEMPERATURE", "0")
    s = load_settings()
    assert s.llm_base_url == "http://localhost:11434/v1"
    assert s.llm_api_key == "secret-key"
    assert s.llm_model == "llama3"
    assert s.llm_max_tokens == 800
    assert s.llm_temperature == 0.0


def test_demo_flag(monkeypatch):
    monkeypatch.setenv("OKEX_DEMO", "1")
    assert load_settings().demo is True
    monkeypatch.setenv("OKEX_DEMO", "0")
    assert load_settings().demo is False


def test_base_url_trailing_slash_stripped(monkeypatch):
    monkeypatch.setenv("OKEX_BASE_URL", "https://sapi.ok-ex.io/")
    assert load_settings().base_url == "https://sapi.ok-ex.io"


def test_bad_numbers_fall_back(monkeypatch):
    monkeypatch.setenv("OKEX_TIMEOUT_SECONDS", "abc")
    monkeypatch.setenv("OKEX_MIN_REQUEST_INTERVAL", "-5")
    monkeypatch.setenv("OKEX_LLM_MAX_TOKENS", "not-a-number")
    s = load_settings()
    assert s.timeout_seconds == 15.0
    assert s.min_request_interval == 0.5
    assert s.llm_max_tokens == 1600
