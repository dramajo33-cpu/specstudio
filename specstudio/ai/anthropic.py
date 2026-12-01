"""Native Anthropic Messages API adapter."""
from __future__ import annotations

from ._http import classify_http_error, normalized_usage, post_json, response_json
from .provider import AIProvider, ChatRequest, ChatResult, ProviderError

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"


class AnthropicProvider(AIProvider):
    name = "anthropic"
    display_name = "Anthropic"

    @staticmethod
    def _request(req: ChatRequest) -> dict:
        system_parts: list[str] = []
        messages: list[dict[str, str]] = []
        for message in req.messages:
            role = message.get("role")
            content = message.get("content")
            if not isinstance(content, str):
                raise ProviderError("provider_error", "يدعم هذا الموائم الرسائل النصية فقط حاليًا.", detail="unsupported_content")
            if role == "system":
                if content:
                    system_parts.append(content)
            elif role in ("user", "assistant"):
                messages.append({"role": role, "content": content})
            else:
                raise ProviderError("provider_error", "دور الرسالة غير مدعوم من Anthropic.", detail="unsupported_role")
        if not messages:
            raise ProviderError("provider_error", "يجب أن يحتوي الطلب على رسالة مستخدم أو مساعد.", detail="messages_required")
        payload = {
            "model": req.model,
            "max_tokens": req.max_tokens,
            "messages": messages,
            "temperature": req.temperature,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        return payload

    @staticmethod
    def _extract(data: dict, status: int) -> ChatResult:
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise ProviderError("provider_error", "بنية استجابة Anthropic غير صالحة.", status, "malformed_response")
        text_parts = [
            block["text"] for block in blocks
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        ]
        if not text_parts:
            raise ProviderError("provider_error", "لم تُرجع Anthropic محتوى نصيًا.", status, "empty_content")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        def token_count(value: object) -> int:
            return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

        input_tokens = token_count(usage.get("input_tokens"))
        output_tokens = token_count(usage.get("output_tokens"))
        cache_creation = token_count(usage.get("cache_creation_input_tokens"))
        cache_read = token_count(usage.get("cache_read_input_tokens"))
        normalized = normalized_usage(
            input_tokens + cache_creation + cache_read,
            output_tokens,
            anthropic_input_tokens=input_tokens,
            anthropic_output_tokens=output_tokens,
            cache_creation_input_tokens=cache_creation,
            cache_read_input_tokens=cache_read,
        )
        return ChatResult(
            text="".join(text_parts),
            model=str(data.get("model") or ""),
            usage=normalized,
            finish_reason=data.get("stop_reason"),
        )

    def chat(self, api_key: str, req: ChatRequest, timeout: float) -> ChatResult:
        response = post_json(
            ANTHROPIC_API_URL,
            api_key,
            {"anthropic-version": ANTHROPIC_VERSION},
            self._request(req),
            timeout,
            key_header="x-api-key",
        )
        if response.status_code != 200:
            raise classify_http_error(response)
        return self._extract(response_json(response), response.status_code)

    def test(self, api_key: str, model: str) -> None:
        self.chat(
            api_key,
            ChatRequest([{"role": "user", "content": "ping"}], model, max_tokens=8, temperature=0),
            timeout=30,
        )
