"""In-process registry for trusted AI provider adapters.

Only adapters installed by SpecStudio are registered here. User-supplied Base URLs
and arbitrary network destinations are intentionally not accepted by this layer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .provider import AIProvider

_PROVIDER_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")


@dataclass(frozen=True)
class ProviderDescriptor:
    id: str
    name: str
    adapter: AIProvider


class ProviderRegistry:
    """Resolves stable provider IDs to provider-neutral AIProvider adapters."""

    def __init__(self) -> None:
        self._providers: dict[str, ProviderDescriptor] = {}

    def register(
        self,
        adapter: AIProvider,
        *,
        provider_id: str | None = None,
        display_name: str | None = None,
    ) -> None:
        raw_id = provider_id if provider_id is not None else getattr(adapter, "name", "")
        if not isinstance(raw_id, str):
            raise ValueError("Provider ID must be a string.")
        provider_id = raw_id
        if provider_id != provider_id.strip() or provider_id != provider_id.lower() or not _PROVIDER_ID_RE.fullmatch(provider_id):
            raise ValueError("Provider IDs must be 2-64 lowercase letters, digits, '_' or '-'.")
        if provider_id in self._providers:
            raise ValueError(f"Provider '{provider_id}' is already registered.")
        name = (display_name or getattr(adapter, "display_name", None) or
                ("Eden AI" if provider_id == "edenai" else provider_id.replace("_", " ").replace("-", " ").title()))
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Provider display name must be a non-empty string.")
        self._providers[provider_id] = ProviderDescriptor(provider_id, name.strip(), adapter)

    def contains(self, provider_id: str) -> bool:
        return provider_id in self._providers

    def get(self, provider_id: str) -> AIProvider:
        try:
            return self._providers[provider_id].adapter
        except KeyError as exc:
            raise LookupError(f"Provider '{provider_id}' is not registered.") from exc

    def describe(self, provider_id: str) -> dict[str, str]:
        try:
            item = self._providers[provider_id]
        except KeyError as exc:
            raise LookupError(f"Provider '{provider_id}' is not registered.") from exc
        return {"id": item.id, "name": item.name}

    def list(self) -> list[dict[str, str]]:
        return [self.describe(provider_id) for provider_id in sorted(self._providers)]
