from app.config import load_settings

ENV_VARS = ("OKEX_BASE_URL", "OKEX_DEMO", "OKEX_TIMEOUT_SECONDS", "OKEX_MIN_REQUEST_INTERVAL")


def test_defaults(monkeypatch):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    s = load_settings()
    assert s.base_url == "https://sapi.ok-ex.io"
    assert s.demo is False
    assert s.timeout_seconds == 15.0
    assert s.min_request_interval == 0.5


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
    s = load_settings()
    assert s.timeout_seconds == 15.0
    assert s.min_request_interval == 0.5
