// عميل API. المتصفح لا يتصل بأي جهة غير الخادم نفسه، ولا يرى مفتاح Eden AI أبدًا.
let csrf = null;
export const setCsrf = (t) => { csrf = t; };

export class ApiError extends Error {
  constructor(status, code, message, details) {
    super(message);
    this.status = status; this.code = code; this.details = details || {};
  }
  /** true إذا لم يصل تأكيد من الخادم (انقطاع/5xx): لا نعتبر العملية محفوظة. */
  get unconfirmed() { return this.status === 0 || this.status >= 500; }
}

export async function api(method, path, body) {
  const headers = {};
  let payload;
  if (method !== 'GET' && csrf) headers['X-CSRF-Token'] = csrf;
  if (body instanceof Blob) { headers['Content-Type'] = 'application/zip'; payload = body; }
  else if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body); }
  let res;
  try {
    res = await fetch(path, { method, headers, body: payload, credentials: 'same-origin' });
  } catch {
    throw new ApiError(0, 'network', 'تعذّر الاتصال بالخادم. تحقق من الاتصال ثم أعد المحاولة.');
  }
  let data = null;
  const ctype = res.headers.get('content-type') || '';
  if (ctype.includes('application/json')) { try { data = await res.json(); } catch { data = null; } }
  if (!res.ok) {
    const e = data && data.error ? data.error : {};
    if (res.status === 401) window.dispatchEvent(new CustomEvent('ss:unauth'));
    throw new ApiError(res.status, e.code || 'http_' + res.status, e.message || 'حدث خطأ في الخادم', e.details);
  }
  return data;
}
