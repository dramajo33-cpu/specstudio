from __future__ import annotations

from types import SimpleNamespace

import pytest

from specstudio.ai.provider import ChatRequest, ProviderError


def _response(payload, status=200, headers=None):
    import json
    return SimpleNamespace(
        status_code=status,
        headers=headers or {},
        text=json.dumps(payload),
        json=lambda: payload,
    )


def test_openai_native_adapter_uses_fixed_official_endpoint():
    from specstudio.ai.openai import OpenAIProvider

    provider = OpenAIProvider()
    assert provider.name == "openai"
    assert provider.base_url == "https://api.openai.com/v1"


def test_anthropic_translates_system_messages_and_normalizes_response(monkeypatch):
    from specstudio.ai import anthropic
    from specstudio.ai.anthropic import AnthropicProvider

    captured = {}

    def fake_post(url, key, headers, body, timeout, **kwargs):
        captured.update(url=url, key=key, headers=headers, body=body, timeout=timeout, kwargs=kwargs)
        return _response({
            "model": "claude-sonnet-test",
            "content": [{"type": "text", "text": "Hello "}, {"type": "text", "text": "world"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 11, "output_tokens": 7, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2},
        })

    monkeypatch.setattr(anthropic, "post_json", fake_post)
    result = AnthropicProvider().chat("anthropic-secret", ChatRequest([
        {"role": "system", "content": "System rule"},
        {"role": "user", "content": "Question"},
        {"role": "assistant", "content": "Prior answer"},
        {"role": "user", "content": "Follow-up"},
    ], "claude-sonnet-test", max_tokens=123, temperature=0.2), 17)

    assert captured["url"] == "https://api.anthropic.com/v1/messages"
    assert captured["key"] == "anthropic-secret"
    assert captured["kwargs"] == {"key_header": "x-api-key"}
    assert captured["headers"]["anthropic-version"] == anthropic.ANTHROPIC_VERSION
    assert captured["body"] == {
        "model": "claude-sonnet-test",
        "max_tokens": 123,
        "messages": [
            {"role": "user", "content": "Question"},
            {"role": "assistant", "content": "Prior answer"},
            {"role": "user", "content": "Follow-up"},
        ],
        "temperature": 0.2,
        "system": "System rule",
    }
    assert result.text == "Hello world"
    assert result.model == "claude-sonnet-test"
    assert result.finish_reason == "end_turn"
    assert result.usage["prompt_tokens"] == 16
    assert result.usage["completion_tokens"] == 7
    assert result.usage["total_tokens"] == 23


def test_gemini_translates_roles_and_system_instruction(monkeypatch):
    from specstudio.ai import gemini
    from specstudio.ai.gemini import GeminiProvider

    captured = {}

    def fake_post(url, key, headers, body, timeout, **kwargs):
        captured.update(url=url, key=key, headers=headers, body=body, timeout=timeout, kwargs=kwargs)
        return _response({
            "modelVersion": "gemini-test",
            "candidates": [{
                "content": {"role": "model", "parts": [{"text": "Gemini "}, {"text": "answer"}]},
                "finishReason": "STOP",
            }],
            "usageMetadata": {"promptTokenCount": 13, "candidatesTokenCount": 5, "thoughtsTokenCount": 2, "totalTokenCount": 20},
        })

    monkeypatch.setattr(gemini, "post_json", fake_post)
    result = GeminiProvider().chat("gemini-secret", ChatRequest([
        {"role": "system", "content": "System rule"},
        {"role": "user", "content": "First"},
        {"role": "user", "content": "Second"},
        {"role": "assistant", "content": "Prior"},
        {"role": "user", "content": "Last"},
    ], "gemini-test", max_tokens=456, temperature=0.3), 19)

    assert captured["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-test:generateContent"
    assert captured["key"] == "gemini-secret"
    assert captured["kwargs"] == {"key_header": "x-goog-api-key"}
    assert captured["body"] == {
        "systemInstruction": {"parts": [{"text": "System rule"}]},
        "contents": [
            {"role": "user", "parts": [{"text": "First"}, {"text": "Second"}]},
            {"role": "model", "parts": [{"text": "Prior"}]},
            {"role": "user", "parts": [{"text": "Last"}]},
        ],
        "generationConfig": {"maxOutputTokens": 456},
    }
    assert result.text == "Gemini answer"
    assert result.model == "gemini-test"
    assert result.finish_reason == "STOP"
    assert result.usage["prompt_tokens"] == 13
    assert result.usage["completion_tokens"] == 5
    assert result.usage["total_tokens"] == 20
    assert result.usage["thoughts_token_count"] == 2


@pytest.mark.parametrize("provider_module,provider_class", [
    ("anthropic", "AnthropicProvider"),
    ("gemini", "GeminiProvider"),
])
def test_native_provider_maps_auth_and_rate_limit_errors(monkeypatch, provider_module, provider_class):
    import importlib

    module = importlib.import_module(f"specstudio.ai.{provider_module}")
    provider = getattr(module, provider_class)()

    for status, expected in ((401, "invalid_api_key"), (429, "rate_limited"), (503, "provider_error"), (302, "provider_error")):
        monkeypatch.setattr(module, "post_json", lambda *a, _status=status, **k: _response({"error": {"message": "do not leak"}}, _status, {"Retry-After": "3"}))
        with pytest.raises(ProviderError) as error:
            provider.chat("secret-value", ChatRequest([{"role": "user", "content": "ping"}], "model"), 10)
        assert error.value.code == expected
        assert "secret-value" not in str(error.value)
        assert error.value.detail != "do not leak"


def test_native_provider_rejects_non_text_content():
    from specstudio.ai.anthropic import AnthropicProvider
    from specstudio.ai.gemini import GeminiProvider

    request = ChatRequest([{"role": "user", "content": [{"type": "text", "text": "hi"}]}], "model")
    for provider in (AnthropicProvider(), GeminiProvider()):
        with pytest.raises(ProviderError) as error:
            provider.chat("secret", request, 10)
        assert error.value.detail == "unsupported_content"


def test_native_provider_connection_tests_use_small_text_requests(monkeypatch):
    from specstudio.ai import anthropic, gemini
    from specstudio.ai.anthropic import AnthropicProvider
    from specstudio.ai.gemini import GeminiProvider

    calls = []

    def anthropic_post(url, key, headers, body, timeout, **kwargs):
        calls.append(("anthropic", body["max_tokens"], body["messages"]))
        return _response({"model": body["model"], "content": [{"type": "text", "text": "ok"}], "usage": {}})

    def gemini_post(url, key, headers, body, timeout, **kwargs):
        calls.append(("gemini", body["generationConfig"]["maxOutputTokens"], body["contents"]))
        return _response({"modelVersion": "test", "candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}]})

    monkeypatch.setattr(anthropic, "post_json", anthropic_post)
    monkeypatch.setattr(gemini, "post_json", gemini_post)
    AnthropicProvider().test("anthropic-secret", "claude-model")
    GeminiProvider().test("gemini-secret", "gemini-model")

    assert calls == [
        ("anthropic", 8, [{"role": "user", "content": "ping"}]),
        ("gemini", 8, [{"role": "user", "parts": [{"text": "ping"}]}]),
    ]


def test_default_app_registers_all_first_party_adapters(tmp_path):
    from conftest import make_settings
    from specstudio.app import create_app

    app = create_app(make_settings(tmp_path))
    try:
        registry = app.state.container.provider_settings._registry
        assert registry.contains("edenai")
        assert registry.contains("openai-compatible")
        assert registry.contains("openai")
        assert registry.contains("anthropic")
        assert registry.contains("gemini")
    finally:
        app.state.container.runs.shutdown()


def test_openai_native_uses_first_party_chat_completion_parameters(monkeypatch):
    from specstudio.ai.openai import OpenAIProvider

    provider = OpenAIProvider()
    captured = {}

    def fake_post(api_key, body, timeout):
        captured.update(body=body, timeout=timeout)
        return _response({
            "model": "gpt-test",
            "choices": [{"message": {"content": "OpenAI answer"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10},
        })

    monkeypatch.setattr(provider, "_post", fake_post)
    result = provider.chat("openai-secret", ChatRequest([
        {"role": "system", "content": "System"},
        {"role": "user", "content": "Hello"},
    ], "gpt-test", max_tokens=77, temperature=0.1), 12)

    assert captured["body"] == {
        "model": "gpt-test",
        "messages": [
            {"role": "system", "content": "System"},
            {"role": "user", "content": "Hello"},
        ],
        "max_completion_tokens": 77,
        "stream": False,
    }
    assert result.text == "OpenAI answer"


def test_shared_http_transport_disables_environment_proxies_and_redirects(monkeypatch):
    from specstudio.ai import _http

    observed = {}

    class FakeSession:
        trust_env = True

        def post(self, url, **kwargs):
            observed.update(url=url, trust_env=self.trust_env, kwargs=kwargs)
            return _response({"ok": True})

        def close(self):
            observed["closed"] = True

    monkeypatch.setattr(_http.requests, "Session", FakeSession)
    response = _http.post_json(
        "https://api.example.test/v1",
        "provider-secret",
        {"anthropic-version": "2023-06-01"},
        {"prompt": "hello"},
        9,
        key_header="x-api-key",
    )
    assert response.status_code == 200
    assert observed["trust_env"] is False
    assert observed["kwargs"]["allow_redirects"] is False
    assert observed["kwargs"]["timeout"] == (10, 9)
    assert observed["kwargs"]["headers"]["x-api-key"] == "provider-secret"
    assert observed["closed"] is True
