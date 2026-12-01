"""First-party OpenAI API adapter (Chat Completions surface)."""
from __future__ import annotations

from .openai_compatible import OpenAICompatibleProvider


class OpenAIProvider(OpenAICompatibleProvider):
    """OpenAI's official API host; unlike the compatible adapter, URL is not user-configurable."""

    name = "openai"
    display_name = "OpenAI"

    def __init__(self) -> None:
        super().__init__("https://api.openai.com/v1")

    def _build_body(self, req):
        # OpenAI recommends max_completion_tokens; temperature is not accepted by
        # several reasoning-model families, so leave it at the model default.
        return {
            "model": req.model,
            "messages": req.messages,
            "max_completion_tokens": req.max_tokens,
            "stream": False,
        }
