"""Configuration selection has no database/network side effects in these tests."""
import json

import pytest

from email_agent import procurement_storage


def test_default_and_explicit_config(tmp_path, monkeypatch):
    monkeypatch.delenv("PROCUREMENT_POSTGRES_CONFIG", raising=False)
    calls = []
    monkeypatch.setattr(procurement_storage, "ProcurementStore", lambda *a, **kw: calls.append((a, kw)))
    path = tmp_path / "fictional.sqlite"
    procurement_storage.open_store(path)
    assert calls[-1] == ((path,), {"model_review": True, "postgres": None})
    config = tmp_path / "private.json"
    config.write_text(json.dumps({"database": "fictional", "user": "test", "password": "secret"}))
    monkeypatch.setenv("PROCUREMENT_POSTGRES_CONFIG", str(config))
    procurement_storage.open_store(path, model_review=False)
    assert calls[-1][1]["postgres"].database == "fictional"
    assert calls[-1][1]["model_review"] is False


@pytest.mark.parametrize("content", [None, "bad-json-secret", '{"password":"secret"}', '[]'])
def test_bad_private_config_never_falls_back_or_leaks(tmp_path, monkeypatch, content):
    config = tmp_path / "private.json"
    if content is not None:
        config.write_text(content)
    monkeypatch.setenv("PROCUREMENT_POSTGRES_CONFIG", str(config))
    def unexpected(*args, **kwargs):
        pytest.fail("invalid explicit config must not open any backend")
    monkeypatch.setattr(procurement_storage, "ProcurementStore", unexpected)
    with pytest.raises(ValueError) as error:
        procurement_storage.open_store(tmp_path / "fictional.sqlite")
    assert str(error.value) == "Invalid private procurement PostgreSQL configuration"
