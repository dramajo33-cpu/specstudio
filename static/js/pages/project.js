import { api } from '../api.js';
import { h, badge, fmtDate, fmtNum, errorCard, errMsg, toast, rawText } from '../dom.js';
import { STAGES, STAGE_STATUS, OUTPUT_STATUS, EVENT_LABELS, stageName } from '../labels.js';
import { getLanguage } from '../i18n.js';

/** هيكل صفحات المشروع: العنوان + التقدم الفعلي + التبويبات. يرجع {body, summary} أو null عند الخطأ. */
export async function projectLayout(ctx, active) {
  const { pid } = ctx.params;
  let s;
  try { s = await api('GET', `/api/projects/${pid}`); } catch (e) {
    ctx.root.replaceChildren(errorCard(e, h('a', { class: 'btn', href: '#/' }, 'العودة إلى المشاريع')));
    return null;
  }
  if (!ctx.alive()) return null;
  const tab = (href, label, key, extra) => h('a', { href, 'aria-current': active === key ? 'page' : null }, extra || null, label);
  const stageTabs = s.stages.map((st) => tab(`#/p/${pid}/stage/${st.key}`, `${st.ordinal}. ${stageName(st.key)}`, st.key, h('span', { class: `dot ${st.status}`, title: STAGE_STATUS[st.status]?.[0] })));
  ctx.root.replaceChildren(
    h('div', { class: 'proj-head' },
      h('div', { class: 'crumbs' }, h('a', { href: '#/' }, 'المشاريع'), ' / ', rawText(s.project.name)),
      h('div', { class: 'row between wrap' }, h('h1', null, rawText(s.project.name)),
        h('div', { class: 'overall' }, h('div', { class: 'row between small' }, h('span', { class: 'muted' }, 'التقدم الفعلي'), h('span', { class: 'pct' }, `${fmtNum(s.progress, 1)}٪`)),
          h('progress', { max: 100, value: s.progress, 'aria-label': 'تقدم المشروع' })))),
    h('nav', { class: 'tabs', 'aria-label': 'أقسام المشروع' },
      tab(`#/p/${pid}`, 'اللوحة', 'dashboard'), stageTabs,
      tab(`#/p/${pid}/docs`, 'الوثائق', 'docs'), tab(`#/p/${pid}/qa`, 'الأسئلة والأجوبة', 'qa'), tab(`#/p/${pid}/decisions`, 'القرارات', 'decisions')));
  const body = h('div', { class: 'proj-body' });
  ctx.root.append(body);
  ctx.setTitle(s.project.name);
  return { body, summary: s };
}

export async function dashboardPage(ctx) {
  const L = await projectLayout(ctx, 'dashboard');
  if (!L) return;
  const { body, summary: s } = L;
  const pid = ctx.params.pid;
  const st = s.state;
  let events = [];
  try {
    const after = Math.max(0, (st.event_sequence || 0) - 12);
    events = (await api('GET', `/api/projects/${pid}/events?after=${after}&limit=50`)).events.reverse();
  } catch { /* اللوحة تعمل بدونه */ }
  if (!ctx.alive()) return;

  const rebuild = async (btn) => {
    btn.disabled = true;
    try { await api('POST', `/api/projects/${pid}/state/rebuild`, {}); toast('أُعيد بناء حالة المشروع من السجلات المحفوظة', 'ok'); ctx.reload(); } catch (e) { toast(errMsg(e), 'bad'); btn.disabled = false; }
  };
  const rebuildBtn = h('button', { class: 'btn sm', type: 'button', onClick: (e) => rebuild(e.currentTarget) }, 'إعادة بناء الحالة من السجلات');

  const stageCards = s.stages.map((x) => {
    const [stl, tone] = STAGE_STATUS[x.status];
    const [outl, outTone] = OUTPUT_STATUS[x.output_status] || [x.output_status, ''];
    const meta = STAGES.find((m) => m.key === x.key);
    return h('article', { class: `card flat stage-card ${x.status}` },
      h('div', { class: 'row between' }, h('span', { class: 'num' }, fmtNum(x.ordinal)), badge(stl, tone)),
      h('h2', null, stageName(x.key)), h('p', { class: 'small muted grow' }, `${stageName(x.key)} — ${getLanguage() === 'en' ? meta.blurb_en : meta.blurb}`),
      h('progress', { max: 100, value: x.progress, 'aria-label': `تقدم ${stageName(x.key)}` }),
      h('div', { class: 'row between small' }, h('span', null, 'المخرجات'), badge(outl, outTone)),
      h('p', { class: 'small muted mono' }, `${x.skill_id}@${x.skill_version}`),
      x.completion_blockers && x.completion_blockers.length ? h('ul', { class: 'small list-clean' }, x.completion_blockers.map((b) => h('li', null, b))) : null,
      h('a', { class: `btn sm ${x.status === 'active' ? 'primary' : ''}`, href: `#/p/${pid}/stage/${x.key}` }, x.status === 'active' ? 'متابعة المرحلة' : (x.status === 'completed' ? 'مراجعة' : 'عرض')));
  });

  const c = s.counts;
  body.replaceChildren(
    h('div', { class: 'card accent' }, h('h2', null, 'الفكرة الأولية'), h('p', { dir: 'auto' }, rawText(s.project.initial_idea))),
    s.stale && s.stale.length ? h('div', { class: 'card tone-warn', role: 'status' },
      h('h2', null, 'مخرجات قد تكون قديمة'), h('p', null, 'تغيّرت معلومة في مرحلة سابقة بعد توليد هذه المخرجات. لا يُعاد تنفيذ أي مرحلة تلقائيًا؛ راجعها بنفسك.'),
      h('ul', { class: 'list-clean' }, s.stale.map((x) => h('li', null, h('a', { href: `#/p/${pid}/docs/${x.document_id}` }, rawText(x.title)), ` (${stageName(x.stage_key)} · v${x.version}) — `,
        x.reasons.map((r) => `${r.label} [v${r.used_version} ← v${r.latest_version}]`).join('، '))))) : null,
    h('section', { 'aria-labelledby': 'stg' }, h('h2', { id: 'stg' }, 'المراحل الأربع'), h('div', { class: 'grid stages' }, stageCards)),
    h('div', { class: 'grid' },
      h('section', { class: 'card flat' }, h('h2', null, 'حالة المشروع (Project State)'),
        h('dl', { class: 'kv' },
          h('dt', null, 'المرحلة الحالية'), h('dd', null, st.stage_status === 'completed' && !st.active_skill ? 'اكتمل المشروع' : `${stageName(s.stages.find((x) => x.status === 'active')?.key)} (${st.active_skill || '—'})`),
          h('dt', null, 'الخطوة التالية'), h('dd', null, rawText(st.next_step)),
          h('dt', null, 'آخر عملية'), h('dd', null, EVENT_LABELS[st.last_operation] || st.last_operation || '—'),
          h('dt', null, 'أسئلة معلّقة'), h('dd', null, fmtNum((st.pending_question_ids || []).length)),
          h('dt', null, 'مخرجات معتمدة'), h('dd', null, fmtNum((st.approved_artifacts || []).length)),
          h('dt', null, 'آخر تحديث'), h('dd', null, fmtDate(st.updated_at))),
        st.blockers && st.blockers.length ? h('div', { class: 'stack' }, h('h3', null, 'العوائق'), h('ul', null, st.blockers.map((b) => h('li', null, rawText(b))))) : null,
        st.missing_info && st.missing_info.length ? h('div', { class: 'stack' }, h('h3', null, 'معلومات ناقصة / أسئلة مفتوحة'), h('ul', null, st.missing_info.map((b) => h('li', { dir: 'auto' }, rawText(b))))) : null,
        h('p', null, rebuildBtn)),
      h('section', { class: 'card flat' }, h('h2', null, 'ما في ذاكرة المشروع'),
        h('ul', { class: 'list-clean' },
          h('li', null, h('a', { href: `#/p/${pid}/docs` }, `الوثائق: ${fmtNum(c.documents)}`)),
          h('li', null, h('a', { href: `#/p/${pid}/qa` }, `الأسئلة: ${fmtNum(c.questions)} · الأجوبة: ${fmtNum(c.answers)}`)),
          h('li', null, h('a', { href: `#/p/${pid}/decisions` }, `القرارات: ${fmtNum(c.decisions)}`)),
          h('li', null, `الرسائل: ${fmtNum(c.messages)} · الأحداث: ${fmtNum(c.events)}`)),
        h('p', null, h('a', { class: 'btn sm', href: `/api/projects/${pid}/export`, download: '' }, 'تصدير المشروع (ZIP)'), ' ',
          h('a', { class: 'btn sm', href: `#/skills?project=${pid}` }, 'المهارات المستخدمة')))),
    h('section', { class: 'card flat', 'aria-labelledby': 'ev' }, h('h2', { id: 'ev' }, 'آخر الأحداث'),
      events.length ? h('ul', { class: 'list-clean' }, events.map((e) => h('li', null, h('span', { class: 'muted small' }, `#${e.sequence_number} · ${fmtDate(e.created_at)} · `),
        EVENT_LABELS[e.event_type] || e.event_type, e.payload && e.payload.stage ? ` (${stageName(e.payload.stage)})` : ''))) : h('p', { class: 'muted' }, 'لا أحداث.')));
}
