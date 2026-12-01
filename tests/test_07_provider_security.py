from __future__ import annotations

import base64
import os
import stat

import pytest

from specstudio.core.crypto import SecretBox, SecretStoreError


def test_master_key_file_is_private_and_stable(tmp_path):
    secrets_dir = tmp_path / "secrets"
    first = SecretBox.load(None, secrets_dir)
    key_path = secrets_dir / "master.key"

    assert stat.S_IMODE(secrets_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    second = SecretBox.load(None, secrets_dir)
    assert first.key_id == second.key_id


def test_master_key_file_rejects_symlink(tmp_path):
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    target = tmp_path / "external.key"
    target.write_bytes(base64.b64encode(b"x" * 32))
    (secrets_dir / "master.key").symlink_to(target)

    with pytest.raises(SecretStoreError):
        SecretBox.load(None, secrets_dir)


def test_master_key_file_rejects_wrong_length(tmp_path):
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "master.key").write_text(base64.b64encode(b"short").decode("ascii"))

    with pytest.raises(SecretStoreError):
        SecretBox.load(None, secrets_dir)


def test_master_key_from_environment_does_not_create_local_file(tmp_path):
    key = base64.b64encode(b"e" * 32).decode("ascii")
    box = SecretBox.load(key, tmp_path / "unused-secrets")
    assert box.key_id
    assert not (tmp_path / "unused-secrets").exists()


def test_model_update_is_tested_before_it_is_saved(api, monkeypatch):
    from specstudio.ai.provider import ProviderError

    original = api.get("/api/ai/settings").json()["model"]

    def reject_model(api_key, model):
        raise ProviderError("provider_error", "Model is unavailable", 400, "invalid_request")

    monkeypatch.setattr(api.provider, "test", reject_model)
    response = api.put("/api/ai/model", {"model": "unavailable-model", "provider": "edenai"})

    assert response.status_code == 200
    assert response.json()["saved"] is False
    assert response.json()["test_result"] == "provider_error"
    assert response.json()["model"] == original
    assert "unavailable-model" not in response.text


def test_model_update_saves_only_after_successful_test(api, monkeypatch):
    calls = []

    def accept_model(api_key, model):
        calls.append((api_key, model))

    monkeypatch.setattr(api.provider, "test", accept_model)
    response = api.put("/api/ai/model", {"model": "verified-model", "provider": "edenai"})

    assert response.status_code == 200
    assert response.json()["saved"] is True
    assert response.json()["test_result"] == "connected"
    assert response.json()["model"] == "verified-model"
    assert calls == [(api.provider.valid_key_prefix + "-key-1234567890abcdef", "verified-model")]


def test_model_can_be_staged_without_key_but_is_not_ready(make_api):
    from fakes import ScriptedProvider

    api_client, _ = make_api(provider=ScriptedProvider())
    try:
        api_client.register()
        response = api_client.put("/api/ai/model", {"model": "gpt-test", "provider": "edenai"})
        assert response.status_code == 200
        assert response.json()["saved"] is True
        assert response.json()["test_result"] == "not_configured"
        assert response.json()["model"] == "gpt-test"
        assert response.json()["ready"] is False
    finally:
        api_client.c.close()
        api_client.app.state.container.runs.shutdown()


def test_provider_error_detail_is_not_persisted_or_returned(api):
    from specstudio.ai.provider import ProviderError

    def fail_with_untrusted_body(api_key, request, timeout):
        raise ProviderError(
            "provider_error",
            "حدث خطأ من مزوّد الذكاء الاصطناعي",
            500,
            "upstream echoed sensitive-body-fragment",
        )

    api.provider.chat = fail_with_untrusted_body
    conn = api.app.state.container.connect()
    try:
        with pytest.raises(ProviderError):
            api.app.state.container.adapter.complete(
                conn,
                api.user["id"],
                [{"role": "system", "content": "system"}, {"role": "user", "content": "input"}],
            )
    finally:
        conn.close()

    view = api.get("/api/ai/settings").json()
    assert view["last_error_code"] == "provider_error"
    assert "sensitive-body-fragment" not in str(view)


def test_key_hint_is_fully_masked(api):
    from conftest import GOOD_KEY

    view = api.get("/api/ai/settings").json()
    assert view["key_hint"] == "••••"
    assert GOOD_KEY not in str(view)


def test_failed_key_rotation_preserves_existing_secret(api, monkeypatch):
    from conftest import GOOD_KEY
    from specstudio.ai.provider import ChatResult, ProviderError

    def reject_only_new_bad_key(api_key, model):
        if api_key.startswith("bad-"):
            raise ProviderError("invalid_api_key", "مفتاح غير صالح", 401)

    monkeypatch.setattr(api.provider, "test", reject_only_new_bad_key)
    failed = api.put("/api/ai/key", {"api_key": "bad-rotated-key-12345", "model": "openai/gpt-latest"})
    assert failed.status_code == 200
    assert failed.json()["saved"] is False
    assert failed.json()["has_key"] is True

    used_keys = []
    def capture_old_key(api_key, request, timeout):
        used_keys.append(api_key)
        return ChatResult(text="ok", model=request.model)

    api.provider.chat = capture_old_key
    conn = api.app.state.container.connect()
    try:
        api.app.state.container.adapter.complete(
            conn,
            api.user["id"],
            [{"role": "system", "content": "system"}, {"role": "user", "content": "input"}],
        )
    finally:
        conn.close()
    assert used_keys == [GOOD_KEY]


def test_secretbox_associated_data_is_bound_to_user_and_provider(tmp_path):
    box = SecretBox.load(None, tmp_path / "secrets")
    ciphertext, nonce = box.encrypt("provider-secret", "user-1|openai")
    assert box.decrypt(ciphertext, nonce, "user-1|openai") == "provider-secret"
    with pytest.raises(SecretStoreError):
        box.decrypt(ciphertext, nonce, "user-2|openai")


def test_eden_ai_transport_disables_environment_proxies_and_redirects(monkeypatch):
    from specstudio.ai.edenai import EdenAIProvider

    observed = {}

    class FakeSession:
        def __init__(self):
            self.trust_env = True

        def post(self, url, *, headers, json, timeout, allow_redirects):
            observed.update(
                trust_env=self.trust_env,
                url=url,
                headers=headers,
                allow_redirects=allow_redirects,
            )
            return object()

        def close(self):
            pass

    monkeypatch.setattr("specstudio.ai._http.requests.Session", FakeSession)
    result = EdenAIProvider("https://api.edenai.run/v3")._post("secret-key-value", {}, 5)
    assert result is not None
    assert observed["trust_env"] is False
    assert observed["allow_redirects"] is False
    assert observed["headers"]["Authorization"] == "Bearer secret-key-value"
