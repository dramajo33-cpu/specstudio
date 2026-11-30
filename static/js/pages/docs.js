import { api } from '../api.js';
import { h, badge, fmtDate, fmtNum, mdBox, diffView, toast, confirmDialog, viewDialog, errMsg, errorCard, spinner, rawText } from '../dom.js';
import { STAGES, OUTPUT_STATUS, DOC_TYPES, stageName } from '../labels.js';
import { translate } from '../i18n.js';
import { projectLayout } from './project.js';

const st = (s) => badge(OUTPUT_STATUS[s]?.[0] || s, OUTPUT_STATUS[s]?.[1] || '');

export async function docsPage(ctx) {
  const L = await projectLayout(ctx, 'docs');
  if (!L) return;
  const { body, summary } = L;
  const pid = ctx.params.pid;
  const { documents } = await api('GET', `/api/projects/${pid}/documents`);
  if (!ctx.alive()) return;
  const staleIds = new Set((summary.stale || []).map((x) => x.document_id));
  const groups = STAGES.map((s) => ({ s, docs: documents.filter((d) => d.stage_key === s.key) })).filter((g) => g.docs.length);
  body.replaceChildren(
    h('h2', null, 'مكتبة الوثائق'),
    h('p', { class: 'muted' }, 'كل تعديل ينشئ إصدارًا جديدًا ولا يستبدل المعتمد. تُحفظ الوثائق في الخادم وترتبط بسجلاتها في قاعدة البيانات.'),
    groups.length ? groups.map((g) => h('section', { class: 'card', 'aria-labelledby': `g-${g.s.key}` }, h('h3', { id: `g-${g.s.key}` }, `${g.s.n}. ${stageName(g.s.key)}`),
      h('div', { class: 'table-wrap' }, h('table', null,
        h('thead', null, h('tr', null, ['الوثيقة', 'المسار', 'الحالي', 'المعتمد', ''].map((t) => h('th', null, t)))),
        h('tbody', null, g.docs.map((d) => h('tr', null,
          h('td', null, h('a', { href: `#/p/${pid}/docs/${d.id}` }, rawText(d.title)), ' ', staleIds.has(d.id) ? badge('قد تكون قديمة', 'warn') : null),
          h('td', { class: 'mono small' }, d.file_path),
          h('td', null, d.current ? [`v${d.current.version_number} `, st(d.current.approval_status)] : '—'),
          h('td', null, d.approved ? `v${d.approved.version_number}` : '—'),
          h('td', null, d.has_unapproved_changes && d.approved ? badge('تعديلات غير معتمدة', 'info') : null))))))))
      : h('div', { class: 'card empty' }, h('p', null, 'لا وثائق بعد. تظهر هنا مخرجات المراحل فور إنتاجها.')));
}

export async function docPage(ctx) {
  const L = await projectLayout(ctx, 'docs');
  if (!L) return;
  const { body, summary } = L;
  const { pid, did } = ctx.params;
  let info, mode = ctx.query?.edit === '1' ? 'edit' : 'view';

  async function load() {
    try { info = await api('GET', `/api/projects/${pid}/documents/${did}`); } catch (e) { body.replaceChildren(errorCard(e, h('a', { class: 'btn', href: `#/p/${pid}/docs` }, 'مكتبة الوثائق'))); return; }
    if (!ctx.alive()) return;
    ctx.setTitle(info.document.title);
    paint();
  }

  function paint() {
    const d = info.document, cur = d.current;
    const stageRow = summary.stages.find((s) => s.key === d.stage_key);
    const tab = (key, label) => h('button', { class: `btn sm ${mode === key ? 'primary' : ''}`, type: 'button', 'aria-pressed': mode === key ? 'true' : 'false', onClick: () => { mode = key; paint(); } }, label);
    body.replaceChildren(
      h('div', { class: 'row between wrap' }, h('div', null, h('h2', null, rawText(d.title)), h('p', { class: 'small muted' }, `${translate(DOC_TYPES[d.document_type] || d.document_type)} · ${stageName(d.stage_key)} · `, h('span', { class: 'mono' }, d.file_path))),
        h('div', { class: 'row' }, cur ? [badge(`v${cur.version_number}`), st(cur.approval_status)] : null)),
      h('div', { class: 'row wrap' }, tab('view', 'عرض'), tab('edit', 'تحرير'), tab('versions', 'الإصدارات والمقارنة'), h('a', { class: 'btn sm ghost', href: `#/p/${pid}/docs` }, '← كل الوثائق')),
      mode === 'view' ? viewPane(d, cur, stageRow) : mode === 'edit' ? editPane(d, cur) : versionsPane(d));
  }

  function staleBox(d, cur) {
    const s = (summary.stale || []).find((x) => x.document_id === d.id && cur && x.version_id === cur.id);
    if (!s) return null;
    const ack = async () => {
      const ok = await confirmDialog({ title: 'تأكيد أن الوثيقة ما زالت صالحة؟', message: 'سيُنشأ إصدار جديد بمصادر محدّثة ويمر عبر المراجعة من جديد؛ لا يُغيَّر المحتوى.', confirmText: 'أكّد الصلاحية' });
      if (!ok) return;
      try { await api('POST', `/api/projects/${pid}/versions/${cur.id}/acknowledge`, { note: 'راجعتُ التغيير ولا أثر له على هذه الوثيقة' }); toast('أُنشئ إصدار جديد بمصادر محدّثة', 'ok'); ctx.reload(); } catch (e) { toast(errMsg(e), 'bad'); }
    };
    return h('div', { class: 'card tone-warn', role: 'status' }, h('strong', null, 'هذه الوثيقة قد تكون قديمة: '), 'تغيّر مصدر اعتمدت عليه بعد توليدها.',
      h('ul', null, s.reasons.map((r) => h('li', null, `${r.label}: استُخدم الإصدار ${r.used_version} والأحدث ${r.latest_version}`))),
      h('p', { class: 'small' }, 'لا يُعاد تنفيذ أي مرحلة تلقائيًا. عدّل الوثيقة يدويًا، أو أعد فتح مرحلتها، أو أكّد أنها ما زالت صالحة.'),
      h('button', { class: 'btn sm', type: 'button', onClick: ack }, 'أكّد أنها ما زالت صالحة'));
  }

  function impactBox(impact) {
    if (!impact || !impact.affected_documents || !impact.affected_documents.length) return null;
    return h('div', { class: 'card tone-warn', role: 'status' }, h('strong', null, 'أثر التغيير: '), impact.summary,
      h('ul', null, impact.affected_documents.map((a) => h('li', null, h('a', { href: `#/p/${pid}/docs/${a.document_id}` }, a.title), ` — ${stageName(a.stage_key)}`))),
      h('p', { class: 'small' }, 'اقتراح: ', impact.suggested_review.join('، '), '. لن يُعاد تنفيذ أي مرحلة دون موافقتك.'));
  }

  function viewPane(d, cur, stageRow) {
    const out = [staleBox(d, cur), impactBox(info.impact)];
    if (cur && cur.approval_status === 'draft') {
      const box = h('div');
      out.push(h('div', { class: 'card tone-info' }, h('p', null, 'هذا الإصدار مسودة. أرسله للمراجعة ليجتاز التحقق الآلي من البنية قبل اعتماده.'),
        h('button', { class: 'btn primary sm', type: 'button', onClick: async () => {
          try {
            const r = await api('POST', `/api/projects/${pid}/documents/${d.id}/versions/${cur.id}/submit`, {});
            if (r.submitted) { toast('أُرسلت الوثيقة للمراجعة', 'ok'); ctx.reload(); } else {
              box.replaceChildren(h('div', { class: 'card tone-bad', role: 'alert' }, h('strong', null, 'لم تجتز التحقق:'), h('ul', null, (r.validation.errors || []).map((e) => h('li', { dir: 'auto' }, e.message || e.code)))));
            }
          } catch (e) { toast(errMsg(e), 'bad'); }
        } }, 'إرسال للمراجعة'), box));
    } else if (cur && cur.approval_status === 'review') {
      if (stageRow && stageRow.status === 'completed') {
        out.push(h('div', { class: 'card tone-info' }, h('p', null, 'هذا إصدار جديد لوثيقة مرحلتها مكتملة. اعتماده يجعله الإصدار المعتمد ويُبقي السابق محفوظًا.'),
          h('button', { class: 'btn primary sm', type: 'button', onClick: async () => {
            const ok = await confirmDialog({ title: 'اعتماد هذا الإصدار؟', message: `سيُعتمد الإصدار ${cur.version_number} ويُصبح السابق «مستبدَلًا».`, confirmText: 'اعتمد' });
            if (!ok) return;
            try { await api('POST', `/api/projects/${pid}/approvals/reapprove`, { version_ids: [cur.id], explicit: true, note: 'اعتماد بعد التعديل' }); toast('اعتُمد الإصدار الجديد', 'ok'); ctx.reload(); } catch (e) { toast(errMsg(e), 'bad'); }
          } }, 'اعتماد الإصدار الجديد')));
      } else {
        out.push(h('div', { class: 'card tone-info' }, 'يُعتمد هذا الإصدار ضمن اعتماد مرحلته. ', h('a', { href: `#/p/${pid}/stage/${d.stage_key}` }, 'اذهب إلى صفحة المرحلة')));
      }
    }
    out.push(h('article', { class: 'card' }, d.content ? mdBox(d.content) : h('p', { class: 'muted' }, 'لا محتوى.')));
    return h('div', null, out);
  }

  function editPane(d, cur) {
    if (!cur) return h('p', { class: 'muted' }, 'لا إصدار للتحرير.');
    const ta = h('textarea', { class: 'code', id: 'ed', 'aria-label': 'محتوى الوثيقة (Markdown)', spellcheck: 'false' });
    ta.value = d.content || '';
    const sum = h('input', { type: 'text', id: 'ed-sum', maxlength: 300, placeholder: 'ما الذي غيّرته؟ (اختياري)' });
    const msg = h('div', { role: 'alert' });
    const btn = h('button', { class: 'btn primary', type: 'button' }, 'حفظ كإصدار جديد');
    btn.addEventListener('click', async () => {
      btn.disabled = true; msg.replaceChildren();
      try {
        const r = await api('PUT', `/api/projects/${pid}/documents/${d.id}`, { base_version_id: cur.id, content: ta.value, change_summary: sum.value.trim() });
        toast(`حُفظ الإصدار v${r.version.version_number}`, 'ok');
        mode = 'view';
        info = await api('GET', `/api/projects/${pid}/documents/${did}`);
        info.impact = r.impact;
        paint();
      } catch (e) {
        msg.replaceChildren(h('div', { class: 'card tone-bad' }, h('p', null, errMsg(e)), e.code === 'stale_edit' ? h('button', { class: 'btn sm', type: 'button', onClick: () => ctx.reload() }, 'أعد تحميل أحدث إصدار') : null));
        btn.disabled = false;
      }
    });
    return h('div', { class: 'card stack' },
      h('p', { class: 'hint' }, 'الحفظ لا يستبدل الإصدار الحالي: يُنشأ إصدار جديد (مسودة) ويُسجَّل أثره على المراحل اللاحقة. إن كان الحالي معتمدًا فيبقى معتمدًا حتى تعتمد الجديد.'),
      ta, h('div', { class: 'field' }, h('label', { for: 'ed-sum' }, 'ملخص التغيير'), sum), msg, h('div', null, btn));
  }

  function versionsPane(d) {
    const vs = info.versions;
    const opts = (sel) => vs.map((v) => h('option', { value: v.id, selected: v.id === sel }, `v${v.version_number}`));
    const a = h('select', { id: 'va', 'aria-label': 'الإصدار الأقدم' }, opts(vs[1]?.id ?? vs[0]?.id));
    const b = h('select', { id: 'vb', 'aria-label': 'الإصدار الأحدث' }, opts(vs[0]?.id));
    const out = h('div');
    const cmp = async () => {
      try {
        const [x, y] = [vs.find((v) => v.id === a.value), vs.find((v) => v.id === b.value)];
        const [older, newer] = x.version_number <= y.version_number ? [x, y] : [y, x];
        const r = await api('GET', `/api/projects/${pid}/documents/${d.id}/diff?a=${older.id}&b=${newer.id}`);
        out.replaceChildren(h('h3', null, `الفروق: v${older.version_number} ← v${newer.version_number}`), diffView(r.diff));
      } catch (e) { toast(errMsg(e), 'bad'); }
    };
    const show = async (v) => {
      try {
        const r = await api('GET', `/api/projects/${pid}/documents/${d.id}/versions/${v.id}`);
        viewDialog(`الإصدار v${v.version_number}`, h('div', { class: 'stack' }, mdBox(r.content),
          h('details', null, h('summary', null, 'المصادر (Provenance)'), r.provenance.length ? h('ul', { class: 'small mono' }, r.provenance.map((p) => h('li', null, `${p.source_type}: ${p.source_ref} (v${p.source_version})`))) : h('p', { class: 'small muted' }, 'لا مصادر مسجّلة.'))));
      } catch (e) { toast(errMsg(e), 'bad'); }
    };
    return h('div', { class: 'stack' },
      h('div', { class: 'card' }, h('div', { class: 'table-wrap' }, h('table', null,
        h('thead', null, h('tr', null, ['الإصدار', 'الحالة', 'بواسطة', 'التاريخ', 'الملخص', 'البصمة', ''].map((t) => h('th', null, t)))),
        h('tbody', null, vs.map((v) => h('tr', null, h('td', null, `v${v.version_number}`), h('td', null, st(v.approval_status)), h('td', null, v.created_by === 'assistant' ? 'المهارة' : 'أنت'),
          h('td', { class: 'small' }, fmtDate(v.created_at)), h('td', { dir: 'auto' }, rawText(v.change_summary || '—')), h('td', { class: 'mono small' }, (v.checksum || '').slice(0, 10)),
          h('td', null, h('button', { class: 'btn sm', type: 'button', onClick: () => show(v) }, 'عرض')))))))),
      vs.length > 1 ? h('div', { class: 'card stack' }, h('h3', null, 'مقارنة إصدارين'), h('div', { class: 'row wrap' }, a, h('span', null, '↔'), b, h('button', { class: 'btn sm', type: 'button', onClick: cmp }, 'قارن')), out) : null);
  }

  body.replaceChildren(h('div', { class: 'empty' }, spinner()));
  await load();
}
