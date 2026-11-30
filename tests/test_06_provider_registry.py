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

        assert migrate(conn) == ["0002_provider_neutral"]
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
    finally:
        conn.close()
