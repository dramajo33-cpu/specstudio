import { api } from '../api.js';
import { h, badge, fmtDate, fmtNum, toast, confirmDialog, errMsg, rawText } from '../dom.js';
import { DECISION_STATUS, stageName } from '../labels.js';
import { projectLayout } from './project.js';
import { translate } from '../i18n.js';

export async function decisionsPage(ctx) {
  const L = await projectLayout(ctx, 'decisions');
  if (!L) return;
  const { body } = L;
  const pid = ctx.params.pid;
  let list = [];

  async function load() {
    try { list = (await api('GET', `/api/projects/${pid}/decisions`)).decisions; } catch (e) { toast(errMsg(e), 'bad'); }
    if (ctx.alive()) paint();
  }
  const act = async (id, what) => {
    try {
      const r = await api('POST', `/api/projects/${pid}/decisions/${id}/${what}`, {});
      toast(what === 'approve' ? 'اعتُمد القرار' : 'رُفض القرار', 'ok');
      if (r.impact && r.impact.affected_documents && r.impact.affected_documents.length) toast(r.impact.summary, 'warn');
      await load();
    } catch (e) { toast(errMsg(e), 'bad'); }
  };

  function modifyForm(latest) {
    const desc = h('textarea', { rows: 3, dir: 'auto', 'aria-label': 'الوصف الجديد' }); desc.value = latest.description;
    const why = h('textarea', { rows: 2, dir: 'auto', 'aria-label': 'السبب الجديد' }); why.value = latest.rationale || '';
    const reason = h('input', { type: 'text', maxlength: 500, 'aria-label': 'سبب التعديل', placeholder: 'سبب التعديل (مطلوب)' });
    const btn = h('button', { class: 'btn sm primary', type: 'button' }, 'سجّل التعديل');
    btn.addEventListener('click', async () => {
      if (!reason.value.trim()) { toast('سبب التعديل مطلوب.', 'warn'); reason.focus(); return; }
      const ok = await confirmDialog({ title: 'تعديل قرار معتمد؟', message: 'يُنشأ إصدار جديد من القرار ويبقى السابق محفوظًا كـ«مستبدَل»، ويُعرض أثر ذلك على المخرجات اللاحقة.', confirmText: 'سجّل التعديل' });
      if (!ok) return;
      try {
        const r = await api('POST', `/api/projects/${pid}/decisions/modify`, { key: latest.decision_key, description: desc.value, rationale: why.value, reason: reason.value.trim() });
        toast(`سُجّل التعديل (الإصدار ${fmtNum(r.version)})`, 'ok');
        if (r.impact && r.impact.affected_documents.length) toast(r.impact.summary, 'warn');
        await load();
      } catch (e) { toast(errMsg(e), 'bad'); }
    });
    return h('details', null, h('summary', null, 'تعديل القرار'), h('div', { class: 'stack' }, h('label', null, 'الوصف', desc), h('label', null, 'السبب', why), reason, h('div', null, btn)));
  }

  function paint() {
    const groups = new Map();
    for (const d of list) { if (!groups.has(d.decision_key)) groups.set(d.decision_key, []); groups.get(d.decision_key).push(d); }
    body.replaceChildren(
      h('h2', null, 'سجل القرارات'),
      h('p', { class: 'muted' }, 'المساعد يقترح فقط؛ القرار لا يصبح معتمدًا إلا باعتمادك أو باعتماد مرحلته. تعديل القرار المعتمد يسجَّل بسبب ولا يمحو التاريخ.'),
      groups.size ? [...groups.entries()].map(([key, vs]) => {
        const latest = vs[0];
        return h('article', { class: 'card flat stack', 'aria-labelledby': `d-${key}` },
          h('div', { class: 'row between wrap' }, h('h3', { id: `d-${key}` }, rawText(latest.title)), h('span', { class: 'mono small muted' }, key)),
          h('ol', { class: 'list-clean', reversed: true }, vs.map((d) => h('li', null,
            h('div', { class: 'row wrap small' }, badge(`الإصدار ${fmtNum(d.version)}`), badge(DECISION_STATUS[d.status]?.[0] || d.status, DECISION_STATUS[d.status]?.[1] || ''), d.stage_key ? badge(stageName(d.stage_key)) : null,
              h('span', { class: 'muted' }, `${fmtDate(d.created_at)} · ${translate(d.created_by === 'user' ? 'أنت' : 'المساعد')}`)),
            h('div', { dir: 'auto' }, rawText(d.description)), d.rationale ? h('div', { class: 'small muted', dir: 'auto' }, `السبب: ${d.rationale}`) : null,
            d.modification_reason ? h('div', { class: 'small', dir: 'auto' }, `سبب التعديل: ${d.modification_reason}`) : null,
            d.status === 'proposed' ? h('div', { class: 'row' }, h('button', { class: 'btn sm primary', type: 'button', onClick: () => act(d.id, 'approve') }, 'اعتماد'), h('button', { class: 'btn sm', type: 'button', onClick: () => act(d.id, 'reject') }, 'رفض')) : null))),
          latest.status === 'approved' ? modifyForm(latest) : null);
      }) : h('div', { class: 'card empty' }, 'لا قرارات بعد. تظهر القرارات التقنية التي تقترحها مرحلة المواصفات هنا.'));
  }
  await load();
}
