"""Provider-neutral contract. Skills and the engine speak ONLY this; they never see keys or HTTP details."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class ChatRequest:
    messages: list[dict]                 # [{"role": "system"|"user"|"assistant", "content": str}]
    model: str
    max_tokens: int = 8000
    temperature: float = 0.4


@dataclass
class ChatResult:
    text: str
    model: str = ""
    usage: dict = field(default_factory=dict)
    finish_reason: str | None = None


class ProviderError(Exception):
    """code ∈ invalid_api_key | network_error | rate_limited | provider_error. `message` is always safe to display/log."""

    def __init__(self, code: str, message: str, http_status: int | None = None, detail: str | None = None):
        super().__init__(message)
        self.code, self.message, self.http_status, self.detail = code, message, http_status, detail


class AIProvider(ABC):
    name: str

    @abstractmethod
    def chat(self, api_key: str, req: ChatRequest, timeout: float) -> ChatResult: ...

    @abstractmethod
    def test(self, api_key: str, model: str) -> None:
        """Raise ProviderError unless an authenticated request succeeds."""
