from __future__ import annotations

import pytest

from specstudio.ai.registry import ProviderRegistry
from specstudio.ai.provider import AIProvider


class MinimalProvider(AIProvider):
    name = "test-provider"

    def test(self, api_key: str, model: str) -> None:
        return None

    def chat(self, api_key, req, timeout):
        raise NotImplementedError


def test_registry_resolves_provider_by_stable_id():
    registry = ProviderRegistry()
    adapter = MinimalProvider()
    registry.register(adapter, display_name="Test Provider")

    assert registry.contains("test-provider")
    assert registry.get("test-provider") is adapter
    assert registry.describe("test-provider") == {"id": "test-provider", "name": "Test Provider"}
    assert registry.list() == [{"id": "test-provider", "name": "Test Provider"}]


@pytest.mark.parametrize("provider_id", ["", "AProvider", "provider id", "../edenai", "x"])
def test_registry_rejects_unsafe_provider_ids(provider_id):
    registry = ProviderRegistry()
    with pytest.raises(ValueError):
        registry.register(MinimalProvider(), provider_id=provider_id)


def test_registry_rejects_duplicate_provider_ids():
    registry = ProviderRegistry()
    registry.register(MinimalProvider())
    with pytest.raises(ValueError):
        registry.register(MinimalProvider())


def test_settings_api_exposes_provider_registry(api):
    response = api.get("/api/ai/settings")
    assert response.status_code == 200
    view = response.json()
    assert view["provider_id"] == "edenai"
    assert view["provider_name"] == "Eden AI"
    assert view["active_provider"] == "edenai"
    assert view["providers"] == [{
        "id": "edenai", "name": "Eden AI", "active": True, "configured": True,
        "ready": True, "model": "openai/gpt-latest",
    }]


def test_selecting_unregistered_provider_is_rejected(api):
    response = api.put("/api/ai/provider", {"provider": "not-installed"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "provider_unavailable"


def test_v1_migration_preserves_existing_encrypted_provider_settings(tmp_path):
    import uuid
    from pathlib import Path

    from specstudio.core.util import sha256_hex
    from specstudio.db.conn import connect, migrate

    migrations = Path(__file__).resolve().parents[1] / "specstudio" / "db" / "migrations"
    initial_sql = (migrations / "0001_initial.sql").read_text(encoding="utf-8")
    conn = connect(tmp_path / "legacy.db")
    try:
        conn.execute(
            "CREATE TABLE schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL, checksum TEXT NOT NULL)"
        )
        conn.executescript(initial_sql)
        conn.execute(
            "INSERT INTO schema_migrations(version,applied_at,checksum) VALUES(?,?,?)",
            ("0001_initial", "2026-11-30T00:00:00Z", sha256_hex(initial_sql)),
        )
        user_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO users(id,username,display_name,password_hash,created_at) VALUES(?,?,?,?,?)",
            (user_id, "legacy-user", "Legacy", "test-hash", "2026-11-30T00:00:00Z"),
        )
        old_ciphertext = b"existing-encrypted-key"
        old_nonce = b"existing-nonce"
        conn.execute(
            "INSERT INTO ai_provider_settings(user_id,provider,model,ciphertext,nonce,key_id,key_hint,fingerprint,"
            "status,last_success_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, "edenai", "openai/gpt-latest", old_ciphertext, old_nonce, "key-v1",
             "••••abcd", "fingerprint", "connected", "2026-11-30T00:00:00Z",
             "2026-11-30T00:00:00Z", "2026-11-30T00:00:00Z"),
        )

        assert migrate(conn) == ["0002_provider_neutral", "0003_openai_compatible", "0004_pin_provider_per_run"]
        preserved = conn.execute(
            "SELECT provider,model,ciphertext,nonce,key_id,status FROM ai_provider_settings WHERE user_id=?",
            (user_id,),
        ).fetchone()
        assert tuple(preserved) == (
            "edenai", "openai/gpt-latest", old_ciphertext, old_nonce, "key-v1", "connected"
        )

        conn.execute(
            "INSERT INTO ai_provider_settings(user_id,provider,model,status,created_at,updated_at) "
            "VALUES(?,?,?,'not_configured',?,?)",
            (user_id, "openai", "gpt-4.1", "2026-11-30T00:00:00Z", "2026-11-30T00:00:00Z"),
        )
        assert conn.execute(
            "SELECT COUNT(*) FROM ai_provider_settings WHERE user_id=?",
            (user_id,),
        ).fetchone()[0] == 2
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert "base_url" in {row[1] for row in conn.execute("PRAGMA table_info(ai_provider_settings)")}
        assert "provider_id" in {row[1] for row in conn.execute("PRAGMA table_info(agent_runs)")}
    finally:
        conn.close()


def test_openai_compatible_base_url_requires_public_https_domain():
    from specstudio.ai.openai_compatible import normalize_base_url
    from specstudio.ai.provider import ProviderError

    assert normalize_base_url("https://api.example.com/v1/") == "https://api.example.com/v1"
    for value in (
        "http://api.example.com/v1",
        "https://127.0.0.1/v1",
        "https://user:pass@example.com/v1",
        "https://example.com:8443/v1",
        "https://example.com/v1?token=x",
    ):
        with pytest.raises(ProviderError):
            normalize_base_url(value)


def test_openai_compatible_rejects_private_dns_answers(monkeypatch):
    import socket
    from specstudio.ai.openai_compatible import _resolve_public_ip
    from specstudio.ai.provider import ProviderError

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))
    ])
    with pytest.raises(ProviderError) as error:
        _resolve_public_ip("attacker.example")
    assert error.value.detail == "ssrf_blocked"


def test_openai_compatible_pins_public_dns_result(monkeypatch):
    import socket
    from specstudio.ai.openai_compatible import _resolve_public_ip

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
    ])
    assert _resolve_public_ip("api.example.com") == "93.184.216.34"


def test_pinned_https_adapter_keeps_tls_hostname():
    from specstudio.ai.openai_compatible import _PinnedHTTPSAdapter

    adapter = _PinnedHTTPSAdapter("api.example.com", "93.184.216.34")
    pool_options = adapter.poolmanager.connection_pool_kw
    assert pool_options["server_hostname"] == "api.example.com"
    assert pool_options["assert_hostname"] == "api.example.com"
    adapter.close()


def test_openai_compatible_normalizes_chat_completion():
    from types import SimpleNamespace
    from specstudio.ai.openai_compatible import OpenAICompatibleProvider
    from specstudio.ai.provider import ChatRequest

    provider = OpenAICompatibleProvider("https://api.example.com/v1")
    provider._post = lambda *a, **k: SimpleNamespace(
        status_code=200,
        headers={},
        text="",
        json=lambda: {
            "model": "sample-model",
            "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
        },
    )
    result = provider.chat("test-key", ChatRequest([{"role": "user", "content": "hi"}], "sample-model"), 10)
    assert result.text == "hello"
    assert result.model == "sample-model"
    assert result.usage["total_tokens"] == 3
    assert result.finish_reason == "stop"


def test_default_app_registers_openai_compatible_provider(tmp_path):
    from conftest import make_settings
    from specstudio.app import create_app

    app = create_app(make_settings(tmp_path))
    registry = app.state.container.provider_settings._registry
    assert registry.contains("edenai")
    assert registry.contains("openai-compatible")
    app.state.container.runs.shutdown()


def test_pinned_adapter_rewrites_connection_target_but_preserves_host(monkeypatch):
    import requests
    from requests.adapters import HTTPAdapter
    from specstudio.ai.openai_compatible import _PinnedHTTPSAdapter

    prepared = requests.Request("POST", "https://api.example.com/v1/chat/completions").prepare()
    observed = {}

    def fake_send(self, request, *args, **kwargs):
        observed["url"] = request.url
        observed["host"] = request.headers["Host"]
        return object()

    monkeypatch.setattr(HTTPAdapter, "send", fake_send)
    adapter = _PinnedHTTPSAdapter("api.example.com", "93.184.216.34")
    adapter.send(prepared)
    assert observed == {
        "url": "https://93.184.216.34/v1/chat/completions",
        "host": "api.example.com",
    }
    adapter.close()


def test_openai_compatible_settings_persist_endpoint_and_reuse_it(tmp_path, monkeypatch):
    from conftest import Api, GOOD_KEY, make_settings
    from fakes import ScriptedProvider
    from specstudio.ai.openai_compatible import OpenAICompatibleProvider
    from specstudio.app import create_app

    checked_urls = []

    def fake_test(self, api_key, model):
        checked_urls.append(self.base_url)

    monkeypatch.setattr(OpenAICompatibleProvider, "test", fake_test)
    eden = ScriptedProvider()
    app = create_app(make_settings(tmp_path), providers=[eden, OpenAICompatibleProvider()])
    client = Api(app, eden)
    try:
        client.register()
        selected = client.put("/api/ai/provider", {"provider": "openai-compatible"})
        assert selected.status_code == 200, selected.text

        saved = client.put("/api/ai/key", {
            "api_key": GOOD_KEY,
            "model": "gpt-4.1",
            "provider": "openai-compatible",
            "base_url": "https://api.example.com/v1",
        })
        assert saved.status_code == 200, saved.text
        assert saved.json()["saved"] is True
        assert saved.json()["base_url"] == "https://api.example.com/v1"
        assert saved.json()["has_key"] is True

        tested = client.post("/api/ai/test", {"provider": "openai-compatible"})
        assert tested.status_code == 200, tested.text
        assert tested.json()["test_result"] == "connected"
        assert checked_urls == [
            "https://api.example.com/v1",
            "https://api.example.com/v1",
        ]
    finally:
        client.c.close()
        app.state.container.runs.shutdown()
