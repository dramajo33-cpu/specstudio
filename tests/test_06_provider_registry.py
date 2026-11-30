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
