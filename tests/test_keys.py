import json
import stat

from app.keys import (
    KEY_EXCHANGE_API,
    KEY_EXCHANGE_SECRET,
    KEY_LLM,
    RuntimeKeyStore,
    mask_secret,
)


def test_env_precedence(monkeypatch, tmp_path):
    store = RuntimeKeyStore(tmp_path / "keys.json")
    store.save({KEY_LLM: "file-key-1234567890"})
    monkeypatch.setenv("OKEX_LLM_API_KEY", "env-key-1234567890")
    value, source = store.resolve(KEY_LLM)
    assert value == "env-key-1234567890"
    assert source == "env"


def test_file_roundtrip_and_masked_status(tmp_path):
    store = RuntimeKeyStore(tmp_path / "keys.json")
    store.save({KEY_EXCHANGE_API: "exchange-key-1234567890", KEY_LLM: "llm-key-1234567890"})
    value, source = store.resolve(KEY_EXCHANGE_API)
    assert value == "exchange-key-1234567890"
    assert source == "file"
    status = store.status()
    assert status[KEY_EXCHANGE_API]["set"] is True
    assert status[KEY_EXCHANGE_API]["source"] == "file"
    # هیچ مقدار کامل در وضعیت نباشد
    raw = json.dumps(status)
    assert "exchange-key-1234567890" not in raw
    assert "llm-key-1234567890" not in raw
    assert status[KEY_EXCHANGE_API]["masked"] == "exch••••7890"


def test_empty_value_keeps_existing(tmp_path):
    store = RuntimeKeyStore(tmp_path / "keys.json")
    store.save({KEY_LLM: "keep-me-1234567890"})
    store.save({KEY_LLM: ""})
    value, _ = store.resolve(KEY_LLM)
    assert value == "keep-me-1234567890"


def test_delete(tmp_path):
    store = RuntimeKeyStore(tmp_path / "keys.json")
    store.save({KEY_EXCHANGE_API: "x1", KEY_EXCHANGE_SECRET: "s1", KEY_LLM: "l1"})
    store.delete(KEY_EXCHANGE_SECRET)
    assert store.resolve(KEY_EXCHANGE_SECRET) == (None, "none")
    assert store.resolve(KEY_EXCHANGE_API) == ("x1", "file")
    store.delete("all")
    assert store.load() == {}


def test_file_permissions_0600(tmp_path):
    path = tmp_path / "keys.json"
    store = RuntimeKeyStore(path)
    store.save({KEY_LLM: "secret-value-1234567890"})
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode == 0o600
    # محتوا معتبر JSON است
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data[KEY_LLM] == "secret-value-1234567890"


def test_unknown_key_rejected(tmp_path):
    store = RuntimeKeyStore(tmp_path / "keys.json")
    try:
        store.save({"hackerKey": "x"})
    except ValueError as exc:
        assert "ناشناخته" in str(exc)
    else:
        raise AssertionError("باید ValueError بدهد")


def test_mask_secret_short_and_none():
    assert mask_secret(None) is None
    assert mask_secret("") is None
    assert mask_secret("abc") == "••••"
    assert mask_secret("abcd1234efgh") == "abcd••••efgh"


def test_corrupt_file_is_safe(tmp_path):
    path = tmp_path / "keys.json"
    path.write_text("{{{نه json", encoding="utf-8")
    store = RuntimeKeyStore(path)
    assert store.load() == {}
    value, source = store.resolve(KEY_LLM)
    assert value is None and source == "none"


def test_no_secrets_in_env_names_only(monkeypatch):
    """متغیرهای محیطی فقط با نام OKEX_* خوانده می‌شوند — هیچ کلید دیگری‌ای در کار نیست."""
    from app.keys import ENV_FOR

    assert set(ENV_FOR.values()) == {
        "OKEX_EXCHANGE_API_KEY",
        "OKEX_EXCHANGE_API_SECRET",
        "OKEX_LLM_API_KEY",
    }
