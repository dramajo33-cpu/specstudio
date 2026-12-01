"""Native Google Gemini generateContent API adapter."""
from __future__ import annotations

from urllib.parse import quote

from ._http import classify_http_error, normalized_usage, post_json, response_json
from .provider import AIProvider, ChatRequest, ChatResult, ProviderError

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiProvider(AIProvider):
    name = "gemini"
    display_name = "Google Gemini"

    @staticmethod
    def _request(req: ChatRequest) -> tuple[str, dict]:
        system_parts: list[str] = []
        contents: list[dict] = []
        for message in req.messages:
            role = message.get("role")
            content = message.get("content")
            if not isinstance(content, str):
                raise ProviderError("provider_error", "يدعم هذا الموائم الرسائل النصية فقط حاليًا.", detail="unsupported_content")
            if role == "system":
                if content:
                    system_parts.append(content)
                continue
            if role not in ("user", "assistant"):
                raise ProviderError("provider_error", "دور الرسالة غير مدعوم من Gemini.", detail="unsupported_role")
            gemini_role = "model" if role == "assistant" else "user"
            if contents and contents[-1]["role"] == gemini_role:
                contents[-1]["parts"].append({"text": content})
            else:
                contents.append({"role": gemini_role, "parts": [{"text": content}]})
        if not contents or not any(item["role"] == "user" for item in contents):
            raise ProviderError("provider_error", "يجب أن يحتوي الطلب على رسالة مستخدم.", detail="messages_required")
        payload = {
            "contents": contents,
            "generationConfig": {
                "maxOutputTokens": req.max_tokens,
            },
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        model = req.model.removeprefix("models/")
        if not model or "/" in model or ":" in model:
            raise ProviderError("provider_error", "اسم نموذج Gemini غير صالح.", detail="model_invalid")
        return f"{GEMINI_API_BASE}/{quote(model, safe='-_.')}:generateContent", payload

    @staticmethod
    def _extract(data: dict, status: int) -> ChatResult:
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
            raise ProviderError("provider_error", "لم يُرجع Gemini مرشحًا صالحًا للاستجابة.", status, "empty_candidates")
        candidate = candidates[0]
        content = candidate.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            raise ProviderError("provider_error", "بنية استجابة Gemini غير صالحة.", status, "malformed_response")
        text_parts = [
            part["text"] for part in parts
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        if not text_parts:
            raise ProviderError("provider_error", "لم يُرجع Gemini محتوى نصيًا.", status, "empty_content")
        usage = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
        normalized = normalized_usage(
            usage.get("promptTokenCount"),
            usage.get("candidatesTokenCount"),
            prompt_token_count=usage.get("promptTokenCount", 0),
            candidates_token_count=usage.get("candidatesTokenCount", 0),
            thoughts_token_count=usage.get("thoughtsTokenCount", 0),
        )
        if isinstance(usage.get("totalTokenCount"), int):
            normalized["total_tokens"] = usage["totalTokenCount"]
        return ChatResult(
            text="".join(text_parts),
            model=str(data.get("modelVersion") or ""),
            usage=normalized,
            finish_reason=candidate.get("finishReason"),
        )

    def chat(self, api_key: str, req: ChatRequest, timeout: float) -> ChatResult:
        url, payload = self._request(req)
        response = post_json(url, api_key, {}, payload, timeout, key_header="x-goog-api-key")
        if response.status_code != 200:
            raise classify_http_error(response)
        return self._extract(response_json(response), response.status_code)

    def test(self, api_key: str, model: str) -> None:
        self.chat(
            api_key,
            ChatRequest([{"role": "user", "content": "ping"}], model, max_tokens=8, temperature=0),
            timeout=30,
        )
