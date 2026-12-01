import { api } from '../api.js';
import { h, badge, fmtDate, toast, errMsg, rawText } from '../dom.js';
import { PROJECT_STATUS } from '../labels.js';
import { translate } from '../i18n.js';

export async function transferPage(ctx) {
  ctx.setTitle('التصدير والاستيراد');
  const { projects } = await api('GET', '/api/projects');
  if (!ctx.alive()) return;
  const out = h('div', { 'aria-live': 'polite' });
  const file = h('input', { type: 'file', id: 'zf', accept: '.zip,application/zip' });
  const btn = h('button', { class: 'btn primary', type: 'button' }, 'استعادة المشروع');
  btn.addEventListener('click', async () => {
    const f = file.files[0];
    if (!f) { toast('اختر ملف ZIP أولًا.', 'warn'); return; }
    btn.disabled = true; out.replaceChildren();
    try {
      const r = await api('POST', '/api/projects/import', f);
      out.replaceChildren(h('div', { class: 'card tone-ok', role: 'status' }, h('strong', null, translate('استُعيد المشروع'), ' «', rawText(r.name), '».'), r.ids_remapped ? ' تعارضت معرّفاته مع مشروع موجود فمُنح معرّفات جديدة، وبقي الأصل كما هو.' : '',
        h('p', null, h('a', { class: 'btn sm primary', href: `#/p/${r.project_id}` }, 'افتح المشروع'))));
      file.value = '';
    } catch (e) {
      out.replaceChildren(h('div', { class: 'card tone-bad', role: 'alert' }, h('strong', null, 'رُفض الاستيراد: '), errMsg(e), e.details && e.details.skill ? h('p', { class: 'small mono' }, `${e.details.skill}${e.details.version ? '@' + e.details.version : ''}`) : null));
    } finally { btn.disabled = false; }
  });

  ctx.root.replaceChildren(
    h('h1', null, 'التصدير والاستيراد'),
    h('section', { class: 'card', 'aria-labelledby': 'ex' }, h('h2', { id: 'ex' }, 'تصدير مشروع'),
      h('p', { class: 'muted' }, 'يحوي الأرشيف المحادثات والأسئلة والأجوبة والقرارات والوثائق بكل إصداراتها والأحداث ونسخًا من المهارات المستخدمة وبصماتها. لا يحوي أي مفاتيح أو أسرار.'),
      projects.length ? h('ul', { class: 'list-clean' }, projects.map((p) => h('li', { class: 'row between wrap' }, h('span', null, h('strong', null, rawText(p.name)), ' ', badge(PROJECT_STATUS[p.status]?.[0] || p.status, PROJECT_STATUS[p.status]?.[1] || ''), h('span', { class: 'small muted' }, ` · ${fmtDate(p.updated_at)}`)),
        h('a', { class: 'btn sm', href: `/api/projects/${p.id}/export`, download: '' }, 'تنزيل ZIP')))) : h('p', { class: 'muted' }, 'لا مشاريع للتصدير.')),
    h('section', { class: 'card', 'aria-labelledby': 'im' }, h('h2', { id: 'im' }, 'استعادة من ZIP'),
      h('p', { class: 'muted' }, 'يُتحقق من الأرشيف قبل أي كتابة: بصمات الوثائق، وسلامة المعرّفات، ووجود نفس إصدارات المهارات على هذا الخادم. أي مخالفة ترفض الاستيراد كاملًا دون تغيير شيء.'),
      h('div', { class: 'field' }, h('label', { for: 'zf' }, 'ملف ZIP'), file), h('p', null, btn), out));
}
