"""Eden AI adapter (official docs: https://docs.edenai.co/ — POST {base}/chat/completions, Bearer auth, model "provider/model").

Facts taken from the official v3 docs: base https://api.edenai.run/v3 ; response text at choices[0].message.content ;
usage{prompt_tokens,completion_tokens,total_tokens}. GET /v3/models is PUBLIC, so it cannot validate a key —
the connection test therefore performs one tiny authenticated chat completion (a few tokens of credit).
HTTP error semantics are not documented by Eden AI; classification below follows standard HTTP meaning.
"""
from __future__ import annotations

import time

import requests

from .provider import AIProvider, ChatRequest, ChatResult, ProviderError


def _redact(text: str, key: str) -> str:
    text = (text or "")[:400]
    return text.replace(key, "[redacted]") if key else text


class EdenAIProvider(AIProvider):
    name = "edenai"

    def __init__(self, base_url: str, retries: int = 2, sleep=time.sleep):
        self.base_url = base_url.rstrip("/")
        self.retries = retries
        self._sleep = sleep

    def _post(self, api_key: str, body: dict, timeout: float) -> requests.Response:
        try:
            return requests.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=body, timeout=(10, timeout),
                allow_redirects=False,          # never forward the Authorization header to a redirect target
            )
        except requests.Timeout as e:
            raise ProviderError("network_error", "انتهت مهلة الاتصال بـ Eden AI", detail="timeout") from e
        except requests.RequestException as e:
            raise ProviderError("network_error", "تعذر الوصول إلى خدمة Eden AI", detail=type(e).__name__) from e

    @staticmethod
    def _classify(resp: requests.Response, key: str) -> ProviderError:
        s = resp.status_code
        snippet = _redact(resp.text, key)
        if s in (401, 403):
            return ProviderError("invalid_api_key", "مفتاح Eden AI غير صالح أو مرفوض", s)
        if s == 429:
            return ProviderError("rate_limited", "تم تجاوز حدود الطلبات لدى Eden AI", s, resp.headers.get("Retry-After"))
        if s == 402:
            return ProviderError("provider_error", "رصيد Eden AI غير كافٍ", s, "insufficient_credits")
        if s in (400, 404, 422):
            return ProviderError("provider_error", "رفض Eden AI الطلب (تحقق من اسم النموذج)", s, snippet)
        if 300 <= s < 400:
            return ProviderError("provider_error", "أعاد Eden AI إعادة توجيه غير متوقعة", s)
        return ProviderError("provider_error", "حدث خطأ من Eden AI", s, snippet)

    def chat(self, api_key: str, req: ChatRequest, timeout: float) -> ChatResult:
        body = {"model": req.model, "messages": req.messages, "max_tokens": req.max_tokens, "temperature": req.temperature, "stream": False}
        attempt = 0
        while True:
            try:
                resp = self._post(api_key, body, timeout)
                if resp.status_code == 200:
                    break
                err = self._classify(resp, api_key)
            except ProviderError as e:
                err = e
            transient = err.code in ("network_error", "rate_limited") or (err.http_status or 0) >= 500
            if transient and attempt < self.retries:
                attempt += 1
                self._sleep(min(2 ** attempt, 8))
                continue
            raise err
        try:
            data = resp.json()
            choice = data["choices"][0]
            text = choice["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise ProviderError("provider_error", "استجابة Eden AI غير مفهومة", resp.status_code, "malformed_response") from e
        if not isinstance(text, str):
            raise ProviderError("provider_error", "استجابة Eden AI فارغة", resp.status_code, "empty_content")
        return ChatResult(text=text, model=str(data.get("model", req.model)), usage=data.get("usage") or {}, finish_reason=choice.get("finish_reason"))

    def test(self, api_key: str, model: str) -> None:
        saved, self.retries = self.retries, 0       # a test must report the truth immediately
        try:
            self.chat(api_key, ChatRequest([{"role": "user", "content": "ping"}], model, max_tokens=8, temperature=0), timeout=30)
        finally:
            self.retries = saved
