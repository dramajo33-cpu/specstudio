"""Shared HTTP transport for built-in providers with fixed, trusted API hosts."""
from __future__ import annotations

import requests

from .provider import ProviderError


def post_json(url: str, api_key: str, headers: dict[str, str], body: dict,
              timeout: float, *, key_header: str = "Authorization") -> requests.Response:
    request_headers = {
        **headers,
        "Content-Type": "application/json",
    }
    if key_header == "Authorization":
        request_headers["Authorization"] = f"Bearer {api_key}"
    else:
        request_headers[key_header] = api_key

    session = requests.Session()
    session.trust_env = False
    try:
        return session.post(
            url,
            headers=request_headers,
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


def classify_http_error(response: requests.Response) -> ProviderError:
    status = response.status_code
    if status in (401, 403):
        return ProviderError("invalid_api_key", "مفتاح API غير صالح أو مرفوض.", status)
    if status == 429:
        return ProviderError(
            "rate_limited",
            "تم تجاوز حدود الطلبات لدى المزوّد.",
            status,
            response.headers.get("Retry-After"),
        )
    if 300 <= status < 400:
        return ProviderError("provider_error", "أعاد المزوّد إعادة توجيه غير مسموحة.", status, "redirect_blocked")
    if status in (400, 404, 422):
        return ProviderError("provider_error", "رفض المزوّد الطلب؛ تحقق من النموذج ومعاملات API.", status, "invalid_request")
    if status >= 500:
        return ProviderError("provider_error", "خدمة المزوّد تواجه خطأً داخليًا.", status, "upstream_error")
    return ProviderError("provider_error", "حدث خطأ من مزوّد الذكاء الاصطناعي.", status, "http_error")


def response_json(response: requests.Response) -> dict:
    try:
        data = response.json()
    except (ValueError, TypeError) as exc:
        raise ProviderError("provider_error", "استجابة المزوّد ليست JSON صالحًا.", response.status_code, "malformed_json") from exc
    if not isinstance(data, dict):
        raise ProviderError("provider_error", "بنية استجابة المزوّد غير صالحة.", response.status_code, "malformed_response")
    return data


def text_content(value: object, *, status: int) -> str:
    if not isinstance(value, str):
        raise ProviderError("provider_error", "أعاد المزوّد محتوى غير نصي.", status, "invalid_content")
    return value


def normalized_usage(input_tokens: object, output_tokens: object, **native: object) -> dict:
    def count(value: object) -> int:
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    prompt = count(input_tokens)
    completion = count(output_tokens)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        **native,
    }
