import os

import pytest
from fastapi.testclient import TestClient

from app.api import accounts, model_keys, server


@pytest.fixture
def keys(monkeypatch, tmp_path):
    monkeypatch.setattr(accounts, "enabled", True)
    monkeypatch.setattr(
        accounts,
        "identity",
        lambda token: (
            {"id": 1, "scope": "sample", "role": token}
            if token in {"admin", "assistant"}
            else None
        ),
    )
    for name in model_keys.FIELDS.values():
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("OPENAI_API_KEY", "initial-chat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("EMBEDDING_BASE_URL", "https://api.siliconflow.cn/v1")
    store = model_keys.KeyStore(tmp_path / "keys.json")
    monkeypatch.setattr(model_keys, "store", store)
    client = TestClient(server.app)
    client.headers["Authorization"] = "Bearer admin"
    return client, store


def test_key_permissions(keys):
    client, store = keys
    for token, status in [("assistant", 403), ("invalid", 401)]:
        client.headers["Authorization"] = "Bearer " + token
        assert client.get("/api/model-keys").status_code == status
        assert (
            client.put(
                "/api/model-keys/chat", json={"value": "private-value"}
            ).status_code
            == status
        )
        assert client.delete("/api/model-keys/chat").status_code == status
    assert not store.path.exists()


def test_key_restore_and_reload(keys):
    client, store = keys
    url = "/api/model-keys/fast"
    result = client.put(url, json={"value": "test-new-fast"})
    assert result.is_success
    assert "test-new-fast" not in result.text and "initial-chat" not in result.text
    assert os.environ["LLM_FAST_API_KEY"] == "test-new-fast"
    assert os.environ["OPENAI_API_KEY"] == "initial-chat"
    os.environ["LLM_FAST_API_KEY"] = ""
    store.load()
    assert os.environ["LLM_FAST_API_KEY"] == "test-new-fast"
    result = client.delete(url)
    assert not os.environ["LLM_FAST_API_KEY"]
    assert next(r for r in result.json() if r["id"] == "fast")["source"] == "shared"


def test_key_invalid_and_busy(keys, monkeypatch):
    client, store = keys
    url = "/api/model-keys/embedding"
    for data in [
        {"value": "initial-chat"},
        {"value": "invalid key"},
        {"key": "private-value"},
    ]:
        result = client.put(url, json=data)
        assert result.status_code in (400, 422)
        assert next(iter(data.values())) not in result.text
    monkeypatch.setattr(server.local_kb, "rebuild_running", lambda: True)
    assert client.put(url, json={"value": "temporary-key"}).status_code == 409
    assert not store.path.exists()
