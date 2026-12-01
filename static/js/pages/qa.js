import { api } from '../api.js';
import { h, badge, fmtDate, fmtNum, fmtPercent, mdBox, toast, randomId, errMsg, rawText } from '../dom.js';
import { STAGES, CLASSIFICATION, QUESTION_STATUS, stageName } from '../labels.js';
import { projectLayout } from './project.js';

export async function qaPage(ctx) {
  const L = await projectLayout(ctx, 'qa');
  if (!L) return;
  const { body } = L;
  const pid = ctx.params.pid;
  let questions = [];
  let fStage = '', fStatus = '';

  async function load() {
    try { questions = (await api('GET', `/api/projects/${pid}/questions`)).questions; } catch (e) { toast(errMsg(e), 'bad'); }
    if (ctx.alive()) paint();
  }

  const results = h('div', { 'aria-live': 'polite' });
  const q = h('input', { type: 'search', id: 'cq', placeholder: 'ابحث في ذاكرة المشروع (أسئلة، إجابات، قرارات، وثائق)…', dir: 'auto' });
  async function search(ev) {
    ev.preventDefault();
    if (!q.value.trim()) { results.replaceChildren(); return; }
    try {
      const r = (await api('GET', `/api/projects/${pid}/context?q=${encodeURIComponent(q.value.trim())}`)).results;
      results.replaceChildren(r.length ? h('ul', { class: 'list-clean' }, r.map((x) => h('li', null, h('strong', null, rawText(x.title)), ' ', badge(x.item_kind), ' ', badge(x.approval_state === 'none' ? 'بلا اعتماد' : x.approval_state, x.approval_state === 'approved' ? 'ok' : ''),
        h('div', { class: 'small muted', dir: 'auto' }, rawText(x.snippet))))) : h('p', { class: 'muted' }, 'لا نتائج.'));
    } catch (e) { toast(errMsg(e), 'bad'); }
  }

  function answerEditor(qn) {
    const cur = qn.current_answer;
    const ta = h('textarea', { rows: 4, dir: 'auto', 'aria-label': 'نص الإجابة الجديد' });
    ta.value = cur ? cur.answer_text : '';
    const sel = h('select', { 'aria-label': 'تصنيف الإجابة' }, [['', 'غير مراجَع'], ['confirmed', 'حقيقة مؤكَّدة'], ['assumption', 'افتراض'], ['suggestion', 'اقتراح']].map(([v, l]) => h('option', { value: v, selected: (cur && cur.classification === v) || (!v && cur && cur.classification === 'unreviewed') }, l)));
    const msg = h('div', { role: 'status' });
    let idem = null, sig = null;
    const btn = h('button', { class: 'btn primary sm', type: 'button' }, 'حفظ كإصدار جديد من الإجابة');
    btn.addEventListener('click', async () => {
      const text = ta.value.trim();
      if (!text) { msg.replaceChildren(h('p', { class: 'save-state bad' }, 'الإجابة فارغة.')); return; }
      const s = `${text}\0${sel.value}`;
      if (!idem || sig !== s) { idem = randomId(); sig = s; }
      btn.disabled = true;
      try {
        const r = await api('POST', `/api/projects/${pid}/questions/${qn.id}/answers`, { text, classification: sel.value || null, idempotency_key: idem });
        toast(`حُفظ الإصدار ${fmtNum(r.answer_version)} من الإجابة؛ بقي السابق محفوظًا`, 'ok');
        if (r.impact && r.impact.affected_documents.length) toast(r.impact.summary, 'warn');
        await load();
      } catch (e) { msg.replaceChildren(h('p', { class: 'save-state bad' }, errMsg(e) + (e.unconfirmed ? ' — لم يؤكد الخادم الحفظ، أعد المحاولة بأمان.' : ''))); btn.disabled = false; }
    });
    return h('details', null, h('summary', null, 'تعديل الإجابة'), h('div', { class: 'stack' }, ta, h('div', { class: 'row wrap' }, sel, btn), msg,
      h('p', { class: 'hint' }, 'التعديل لا يمحو الإجابة السابقة. إن كان لها أثر على مخرجات لاحقة سيظهر لك.')));
  }

  function card(qn) {
    const [sl, st] = QUESTION_STATUS[qn.status] || [qn.status, ''];
    return h('article', { class: 'card flat stack', 'aria-labelledby': `qq-${qn.id}` },
      h('div', { class: 'row between wrap' }, h('strong', { id: `qq-${qn.id}` }, stageName(qn.stage_key)), h('div', { class: 'row' }, qn.source === 'ai' ? badge('من المهارة') : badge(qn.source || ''), badge(sl, st))),
      mdBox(qn.question_text),
      qn.hypothesis ? h('p', { class: 'small muted', dir: 'auto' }, `فرضية المساعد وقتها: ${qn.hypothesis}`, typeof qn.confidence === 'number' ? `${translate(' (ثقة ')}${fmtPercent(qn.confidence)}${translate(')')}` : '') : null,
      qn.guess ? h('p', { class: 'small muted', dir: 'auto' }, `تخمين المساعد: ${qn.guess}`) : null,
      qn.answers.length ? h('div', null, h('h3', null, 'الإجابات'), h('ol', { class: 'list-clean', reversed: true }, qn.answers.map((a) => h('li', null,
        h('div', { class: 'row wrap small' }, badge(`الإصدار ${fmtNum(a.version)}`, a.version === qn.answers[0].version ? 'brand' : ''), badge(CLASSIFICATION[a.classification]?.[0] || a.classification, CLASSIFICATION[a.classification]?.[1] || ''),
          h('span', { class: 'muted' }, fmtDate(a.created_at)),
          a.version === qn.answers[0].version ? h('select', { 'aria-label': 'تغيير التصنيف', onChange: async (e) => {
            try { await api('POST', `/api/projects/${pid}/answers/${a.id}/classification`, { classification: e.target.value }); toast('حُدّث التصنيف', 'ok'); await load(); } catch (er) { toast(errMsg(er), 'bad'); }
          } }, Object.entries(CLASSIFICATION).map(([v, [l]]) => h('option', { value: v, selected: v === a.classification }, l))) : null),
        h('div', { dir: 'auto' }, rawText(a.answer_text))))))
        : h('p', { class: 'muted small' }, 'لا إجابة بعد.'),
      qn.answers.length ? answerEditor(qn) : null);
  }

  function paint() {
    const list = questions.filter((x) => (!fStage || x.stage_key === fStage) && (!fStatus || x.status === fStatus));
    body.replaceChildren(
      h('h2', null, 'الأسئلة والأجوبة'),
      h('p', { class: 'muted' }, 'كل سؤال سجل مستقل وكل إجابة مرتبطة به بإصدارها. الافتراض لا يتحول إلى حقيقة إلا بتصنيفك.'),
      h('form', { class: 'card row wrap', role: 'search', onSubmit: search }, h('div', { class: 'grow', style: null }, q), h('button', { class: 'btn', type: 'submit' }, 'بحث')),
      results,
      h('div', { class: 'row wrap' },
        h('select', { 'aria-label': 'تصفية بالمرحلة', onChange: (e) => { fStage = e.target.value; paint(); } }, h('option', { value: '' }, 'كل المراحل'), STAGES.map((s) => h('option', { value: s.key, selected: s.key === fStage }, stageName(s.key)))),
        h('select', { 'aria-label': 'تصفية بالحالة', onChange: (e) => { fStatus = e.target.value; paint(); } }, h('option', { value: '' }, 'كل الحالات'), Object.entries(QUESTION_STATUS).map(([v, [l]]) => h('option', { value: v, selected: v === fStatus }, l))),
        h('span', { class: 'muted small' }, `${fmtNum(list.length)} من ${fmtNum(questions.length)}`)),
      list.length ? h('div', { class: 'stack' }, list.map(card)) : h('div', { class: 'card empty' }, 'لا أسئلة مطابقة.'));
  }
  await load();
}
