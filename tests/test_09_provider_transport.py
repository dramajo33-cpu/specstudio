from __future__ import annotations

from types import SimpleNamespace

import pytest
import requests

from specstudio.ai import _http
from specstudio.ai.provider import ProviderError


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._payload = payload

    def json(self):
        if isinstance(self._payload, BaseException):
            raise self._payload
        return self._payload


@pytest.mark.parametrize(
    ("transport_error", "expected_detail"),
    [
        (requests.Timeout("timeout contained secret-key"), "timeout"),
        (requests.ConnectionError("connection contained secret-key"), "ConnectionError"),
    ],
)
def test_post_json_normalizes_transport_failures_and_closes_session(
    monkeypatch, transport_error, expected_detail
):
    observed = {}

    class FakeSession:
        trust_env = True

        def post(self, url, **kwargs):
            observed["trust_env"] = self.trust_env
            observed["url"] = url
            observed["kwargs"] = kwargs
            raise transport_error

        def close(self):
            observed["closed"] = True

    monkeypatch.setattr(_http.requests, "Session", FakeSession)

    with pytest.raises(ProviderError) as raised:
        _http.post_json(
            "https://provider.example/v1/messages",
            "secret-key",
            {},
            {"prompt": "hello"},
            7,
        )

    assert raised.value.code == "network_error"
    assert raised.value.detail == expected_detail
    assert "secret-key" not in str(raised.value)
    assert "secret-key" not in str(raised.value.detail)
    assert observed["trust_env"] is False
    assert observed["kwargs"]["allow_redirects"] is False
    assert observed["kwargs"]["timeout"] == (10, 7)
    assert observed["closed"] is True


@pytest.mark.parametrize(
    ("status", "expected_code", "expected_detail"),
    [
        (301, "provider_error", "redirect_blocked"),
        (400, "provider_error", "invalid_request"),
        (401, "invalid_api_key", None),
        (403, "invalid_api_key", None),
        (404, "provider_error", "invalid_request"),
        (422, "provider_error", "invalid_request"),
        (429, "rate_limited", "12"),
        (500, "provider_error", "upstream_error"),
        (503, "provider_error", "upstream_error"),
        (418, "provider_error", "http_error"),
    ],
)
def test_shared_http_error_classification_is_stable_and_does_not_expose_body(
    status, expected_code, expected_detail
):
    response = SimpleNamespace(
        status_code=status,
        headers={"Retry-After": "12"},
        text='{"error":"private upstream diagnostic"}',
    )

    error = _http.classify_http_error(response)

    assert error.code == expected_code
    assert error.detail == expected_detail
    assert "private upstream diagnostic" not in str(error)
    assert "private upstream diagnostic" not in str(error.detail)


@pytest.mark.parametrize(
    ("payload", "expected_detail"),
    [
        (ValueError("not-json"), "malformed_json"),
        (["not", "an", "object"], "malformed_response"),
        (None, "malformed_response"),
    ],
)
def test_response_json_rejects_malformed_or_non_object_payloads(payload, expected_detail):
    response = FakeResponse(status_code=502, payload=payload)

    with pytest.raises(ProviderError) as raised:
        _http.response_json(response)

    assert raised.value.code == "provider_error"
    assert raised.value.http_status == 502
    assert raised.value.detail == expected_detail


def test_response_json_returns_only_json_objects():
    response = FakeResponse(payload={"id": "response-1", "ok": True})

    assert _http.response_json(response) == {"id": "response-1", "ok": True}


@pytest.mark.parametrize("value", [None, 42, [], {"text": "not-a-string"}])
def test_text_content_rejects_non_text_values(value):
    with pytest.raises(ProviderError) as raised:
        _http.text_content(value, status=200)

    assert raised.value.code == "provider_error"
    assert raised.value.http_status == 200
    assert raised.value.detail == "invalid_content"


def test_text_content_accepts_empty_and_non_empty_strings():
    assert _http.text_content("answer", status=200) == "answer"
    assert _http.text_content("", status=200) == ""


def test_normalized_usage_sanitizes_invalid_token_counts():
    usage = _http.normalized_usage(
        True,
        -3,
        native_input_tokens="unknown",
        native_output_tokens=4,
    )

    assert usage == {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "native_input_tokens": "unknown",
        "native_output_tokens": 4,
    }
