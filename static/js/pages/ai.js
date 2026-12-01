import { api } from '../api.js';
import { h, badge, fmtDate, toast, confirmDialog, errMsg, spinner } from '../dom.js';
import { PROVIDER_STATUS } from '../labels.js';
import { translate } from '../i18n.js';

export async function aiPage(ctx) {
  ctx.setTitle('إعدادات الذكاء الاصطناعي');
  let view = await api('GET', '/api/ai/settings');
  if (!ctx.alive()) return;
  let testing = false;
  let note = null;     // رسالة نتيجة آخر عملية

  const changed = () => window.dispatchEvent(new CustomEvent('ss:ai-changed'));

  async function run(fn) {
    testing = true; paint();
    try { return await fn(); } catch (e) { toast(errMsg(e), 'bad'); } finally { testing = false; }
  }

  async function chooseProvider(providerId) {
    await run(async () => {
      view = await api('PUT', '/api/ai/provider', { provider: providerId });
      note = { tone: '', text: `تم اختيار ${view.provider_name || view.provider} كمزوّد نشط.` };
      changed();
    });
    paint();
  }

  function paint() {
    const code = testing ? 'testing' : (view.status || 'not_configured');
    const providerPicker = (view.providers || []).length > 1
      ? h('div', { class: 'field' },
          h('label', { for: 'ai-provider' }, 'المزوّد النشط'),
          h('select', {
            id: 'ai-provider',
            value: view.active_provider,
            disabled: testing,
            onChange: (event) => chooseProvider(event.target.value),
          }, ...(view.providers || []).map((p) => h('option', { value: p.id }, p.name))))
      : null;
    const ps = PROVIDER_STATUS[code] || PROVIDER_STATUS.provider_error;
    const keyIn = h('input', { id: 'k', type: 'password', autocomplete: 'off', spellcheck: 'false', autocapitalize: 'none', dir: 'ltr', placeholder: view.has_key ? 'أدخل مفتاحًا جديدًا للاستبدال' : 'الصق مفتاح API', 'aria-describedby': 'k-h' });
    const showBtn = h('button', { class: 'btn', type: 'button', 'aria-pressed': 'false', onClick: () => { const p = keyIn.type === 'password'; keyIn.type = p ? 'text' : 'password'; showBtn.textContent = translate(p ? 'إخفاء' : 'إظهار'); showBtn.setAttribute('aria-pressed', String(p)); } }, 'إظهار');
    const model = h('input', { id: 'm', type: 'text', value: view.model || '', dir: 'ltr', autocomplete: 'off', 'aria-describedby': 'm-h' });
    const baseUrl = view.provider_id === 'openai-compatible'
      ? h('input', { id: 'base-url', type: 'url', value: view.base_url || '', dir: 'ltr', autocomplete: 'url', placeholder: 'https://api.example.com/v1', required: true })
      : null;

    const save = () => run(async () => {
      const k = keyIn.value.trim();
      if (!k) { toast('أدخل المفتاح أولًا.', 'warn'); return; }
      const r = await api('PUT', '/api/ai/key', { api_key: k, model: model.value.trim() || undefined, provider: view.provider_id, ...(baseUrl ? { base_url: baseUrl.value.trim() } : {}) });
      view = r;
      if (r.saved) { note = { tone: 'ok', text: 'نجحت المصادقة وحُفظ المفتاح مشفّرًا على الخادم. لن يُعرض مجددًا.' }; keyIn.value = ''; }
      else { note = { tone: 'bad', text: `لم يُحفظ المفتاح الجديد (${translate((PROVIDER_STATUS[r.test_result] || {}).ar || r.test_result)}). بقي الإعداد السابق كما هو.` }; }
      changed();
    }).then(paint);

    const test = () => run(async () => {
      if (baseUrl && baseUrl.value.trim() !== (view.base_url || '')) {
        toast('احفظ مفتاح API مع عنوان Base URL الجديد أولًا.', 'warn');
        return;
      }
      const r = await api('POST', '/api/ai/test', { provider: view.provider_id });
      view = r;
      note = { tone: r.test_result === 'connected' ? 'ok' : 'bad', text: translate((PROVIDER_STATUS[r.test_result] || {}).ar || r.test_result) };
      changed();
    }).then(paint);

    const saveModel = () => run(async () => {
      const result = await api('PUT', '/api/ai/model', { model: model.value.trim(), provider: view.provider_id });
      view = result;
      if (!result.saved) {
        note = { tone: 'bad', text: `لم يُعتمد النموذج الجديد (${translate(PROVIDER_STATUS[result.test_result]?.ar || result.test_result)})؛ بقي النموذج السابق كما هو.` };
      } else if (result.test_result === 'not_configured') {
        note = { tone: 'warn', text: 'حُفظ النموذج، لكن أضف مفتاح API لاختباره.' };
      } else {
        note = { tone: 'ok', text: 'تم اختبار النموذج وحفظه بنجاح.' };
      }
      changed();
    }).then(paint);

    const remove = async () => {
      const ok = await confirmDialog({ title: 'حذف مفتاح المزوّد؟', message: 'ستتوقف المراحل الأربع عن إرسال الطلبات عبر هذا المزوّد حتى تضيف مفتاحًا جديدًا. تبقى كل محادثاتك وإجاباتك محفوظة.', confirmText: 'احذف المفتاح', danger: true });
      if (!ok) return;
      await run(async () => { view = await api('DELETE', '/api/ai/key', { provider: view.provider_id }); note = { tone: '', text: 'حُذف المفتاح من الخادم.' }; changed(); });
      paint();
    };

    ctx.root.replaceChildren(
      h('h1', null, 'إعدادات الذكاء الاصطناعي'),
      providerPicker ? h('div', { class: 'card' }, providerPicker) : null,
      h('div', { class: 'card accent', 'aria-labelledby': 'st' },
        h('h2', { id: 'st' }, `مزوّد الذكاء الاصطناعي: ${view.provider_name || view.provider || 'غير محدد'}`),
        h('div', { class: 'statusline', role: 'status', 'aria-live': 'polite' }, testing ? spinner(true) : null, badge(translate(ps.ar), ps.tone)),
        note ? h('p', { class: `save-state ${note.tone}`, role: 'status' }, note.text) : null,
        h('dl', { class: 'kv' },
          h('dt', null, 'المفتاح المحفوظ'), h('dd', { class: 'mono' }, view.has_key ? view.key_hint : '—'),
          h('dt', null, 'النموذج'), h('dd', { class: 'mono' }, view.model),
          h('dt', null, 'آخر اختبار ناجح'), h('dd', null, fmtDate(view.last_success_at)),
          h('dt', null, 'آخر محاولة اختبار'), h('dd', null, view.last_attempt_at ? `${fmtDate(view.last_attempt_at)} — ${translate(PROVIDER_STATUS[view.last_attempt_status]?.ar || view.last_attempt_status)}` : '—'),
          h('dt', null, 'جاهز لتشغيل المراحل'), h('dd', null, view.ready ? badge('نعم', 'ok') : badge('لا', 'warn')))),
      baseUrl ? h('div', { class: 'card' },
        h('h2', null, 'عنوان الخدمة والبروتوكول'),
        h('div', { class: 'field' }, h('label', { for: 'base-url' }, 'Base URL (HTTPS)'), baseUrl,
          h('p', { class: 'hint' }, 'يدعم بروتوكول OpenAI Chat Completions. يجب أن يكون النطاق عامًا ويعمل عبر HTTPS على المنفذ 443؛ تُرفض عناوين الشبكات المحلية وإعادة التوجيه.'))) : null,
      h('form', { class: 'card', onSubmit: (e) => { e.preventDefault(); save(); } },
        h('h2', null, view.has_key ? 'استبدال المفتاح (Update API Key)' : 'إضافة مفتاح API'),
        h('div', { class: 'field' }, h('label', { for: 'k' }, 'مفتاح API'), h('div', { class: 'key-row' }, keyIn, showBtn),
          h('p', { class: 'hint', id: 'k-h' }, 'يُرسل المفتاح مرة واحدة إلى الخادم عبر اتصال آمن، ويُختبر هناك، ثم يُحفظ مشفّرًا. لا يُعرض بعد الحفظ، ولا يدخل ملفات التصدير ولا السجلات، ولا يتصل المتصفح بالمزوّد مباشرة.')),
        h('div', { class: 'row wrap' },
          h('button', { class: 'btn primary', type: 'submit', disabled: testing }, view.has_key ? 'اختبر المفتاح الجديد واستبدله' : 'اختبر واحفظ المفتاح'),
          h('button', { class: 'btn', type: 'button', disabled: !view.has_key || testing, onClick: test }, 'Test Connection — اختبار الاتصال'),
          h('button', { class: 'btn danger', type: 'button', disabled: !view.has_key || testing, onClick: remove }, 'Remove API Key — حذف المفتاح')),
        h('p', { class: 'hint' }, 'يختبر SpecStudio المفتاح بطلب صغير إلى المزوّد قبل حفظه. عند فشل استبدال المفتاح يبقى المفتاح السابق فعّالًا.')),
      h('div', { class: 'card' },
        h('h2', null, 'النموذج'),
        h('div', { class: 'field' }, h('label', { for: 'm' }, 'اسم النموذج'), model, h('p', { class: 'hint', id: 'm-h' }, 'أدخل معرّف النموذج كما يحدده المزوّد.')),
        h('button', { class: 'btn', type: 'button', disabled: testing, onClick: saveModel }, 'حفظ اسم النموذج')));
  }
  paint();
}
