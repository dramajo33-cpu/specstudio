"""OpenAI Chat Completions adapter with DNS-pinned HTTPS egress.

Arbitrary user-supplied endpoints are accepted only over HTTPS on port 443.
DNS answers are validated and the connection is pinned to a validated public IP;
TLS SNI and certificate verification continue to use the original hostname.
Redirects and environment proxies are disabled to prevent credential forwarding
and proxy-based SSRF bypasses.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3 import PoolManager

from .provider import AIProvider, ChatRequest, ChatResult, ProviderError


def normalize_base_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 2048:
        raise ProviderError("provider_error", "أدخل عنوان Base URL صالحًا.", detail="base_url_invalid")
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError as exc:
        raise ProviderError("provider_error", "عنوان Base URL غير صالح.", detail="base_url_invalid") from exc
    if (
        parts.scheme.lower() != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
        or parts.query
        or parts.fragment
    ):
        raise ProviderError("provider_error", "يجب أن يكون Base URL عنوان HTTPS عامًا على المنفذ 443 دون بيانات دخول أو معاملات.", detail="base_url_invalid")
    try:
        host = parts.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ProviderError("provider_error", "اسم النطاق في Base URL غير صالح.", detail="base_url_invalid") from exc
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass  # A DNS hostname is expected here.
    else:
        raise ProviderError("provider_error", "استخدم اسم نطاق عامًا، ولا تستخدم عنوان IP مباشرًا.", detail="base_url_invalid")
    if not host or any(not label or len(label) > 63 for label in host.split(".")):
        raise ProviderError("provider_error", "اسم النطاق في Base URL غير صالح.", detail="base_url_invalid")
    path = parts.path.rstrip("/")
    if any(segment in (".", "..") for segment in path.split("/")):
        raise ProviderError("provider_error", "مسار Base URL غير صالح.", detail="base_url_invalid")
    return urlunsplit(("https", host, path, "", ""))


def _resolve_public_ip(host: str) -> str:
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ProviderError("network_error", "تعذّر العثور على عنوان خادم المزوّد.", detail="dns_error") from exc
    addresses = []
    for answer in answers:
        try:
            address = ipaddress.ip_address(answer[4][0])
        except ValueError as exc:
            raise ProviderError("provider_error", "أعاد DNS عنوانًا غير صالح.", detail="dns_invalid") from exc
        if not address.is_global:
            raise ProviderError("provider_error", "عنوان الخادم يشير إلى شبكة غير عامة؛ تم رفض الاتصال.", detail="ssrf_blocked")
        addresses.append(str(address))
    if not addresses:
        raise ProviderError("network_error", "لم يُرجع DNS أي عنوان للخادم.", detail="dns_empty")
    return sorted(set(addresses))[0]


class _PinnedHTTPSAdapter(HTTPAdapter):
    def __init__(self, hostname: str, address: str):
        self.hostname = hostname
        self.address = address
        super().__init__(max_retries=0)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        pool_kwargs["assert_hostname"] = self.hostname
        pool_kwargs["server_hostname"] = self.hostname
        self.poolmanager = PoolManager(
            num_pools=connections, maxsize=maxsize, block=block, **pool_kwargs
        )

    def send(self, request, *args, **kwargs):
        parts = urlsplit(request.url)
        request.headers["Host"] = self.hostname
        address = f"[{self.address}]" if ":" in self.address else self.address
        request.url = urlunsplit(("https", address, parts.path, parts.query, ""))
        return super().send(request, *args, **kwargs)


def _redact(text: str, key: str) -> str:
    return (text or "")[:400].replace(key, "[redacted]") if key else (text or "")[:400]


class OpenAICompatibleProvider(AIProvider):
    name = "openai-compatible"
    display_name = "OpenAI-compatible"

    def __init__(self, base_url: str | None = None):
        self.base_url = normalize_base_url(base_url) if base_url else None

    def _post(self, api_key: str, body: dict, timeout: float) -> requests.Response:
        if not self.base_url:
            raise ProviderError("provider_error", "Base URL مطلوب لهذا المزوّد.", detail="base_url_required")
        parts = urlsplit(self.base_url)
        address = _resolve_public_ip(parts.hostname)
        session = requests.Session()
        session.trust_env = False
        session.mount("https://", _PinnedHTTPSAdapter(parts.hostname, address))
        try:
            return session.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=body,
                timeout=(10, timeout),
                allow_redirects=False,
            )
        except requests.Timeout as exc:
            raise ProviderError("network_error", "انتهت مهلة الاتصال بمزوّد الذكاء الاصطناعي.", detail="timeout") from exc
        except requests.RequestException as exc:
            raise ProviderError("network_error", "تعذّر الوصول إلى مزوّد الذكاء الاصطناعي.", detail=type(exc).__name__) from exc
        finally:
            session.close()

    @staticmethod
    def _classify(response: requests.Response, key: str) -> ProviderError:
        status = response.status_code
        detail = _redact(response.text, key)
        if status in (401, 403):
            return ProviderError("invalid_api_key", "مفتاح API غير صالح أو مرفوض.", status)
        if status == 429:
            return ProviderError("rate_limited", "تم تجاوز حدود الطلبات لدى المزوّد.", status, response.headers.get("Retry-After"))
        if 300 <= status < 400:
            return ProviderError("provider_error", "أعاد المزوّد إعادة توجيه غير مسموحة.", status, "redirect_blocked")
        if status in (400, 404, 422):
            return ProviderError("provider_error", "رفض المزوّد الطلب؛ تحقق من النموذج وإعدادات API.", status, detail)
        return ProviderError("provider_error", "حدث خطأ من مزوّد الذكاء الاصطناعي.", status, detail)

    def _build_body(self, req: ChatRequest) -> dict:
        return {
            "model": req.model,
            "messages": req.messages,
            "max_tokens": req.max_tokens,
            "temperature": req.temperature,
            "stream": False,
        }

    def chat(self, api_key: str, req: ChatRequest, timeout: float) -> ChatResult:
        body = self._build_body(req)
        response = self._post(api_key, body, timeout)
        if response.status_code != 200:
            raise self._classify(response, api_key)
        try:
            data = response.json()
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError("provider_error", "استجابة المزوّد غير مفهومة.", response.status_code, "malformed_response") from exc
        if not isinstance(content, str):
            raise ProviderError("provider_error", "أعاد المزوّد محتوى غير نصي.", response.status_code, "invalid_content")
        usage = data.get("usage") or {}
        if not isinstance(usage, dict):
            usage = {}
        return ChatResult(
            text=content,
            model=str(data.get("model") or req.model),
            usage=usage,
            finish_reason=choice.get("finish_reason"),
        )

    def test(self, api_key: str, model: str) -> None:
        self.chat(
            api_key,
            ChatRequest([{"role": "user", "content": "ping"}], model, max_tokens=8, temperature=0),
            timeout=30,
        )
