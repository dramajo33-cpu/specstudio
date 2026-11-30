// مسودات محلية مؤقتة فقط (إجابة لم يؤكد الخادم حفظها). ليست مصدر حقيقة: قاعدة بيانات الخادم هي المصدر.
const P = 'ss:draft:';
export function loadDraft(key) {
  try { const v = localStorage.getItem(P + key); return v ? JSON.parse(v) : null; } catch { return null; }
}
export function saveDraft(key, obj) {
  try { localStorage.setItem(P + key, JSON.stringify({ ...obj, ts: Date.now() })); } catch { /* التخزين قد يكون معطّلًا */ }
}
export function clearDraft(key) {
  try { localStorage.removeItem(P + key); } catch { /* تجاهل */ }
}
