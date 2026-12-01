import { api } from '../api.js';
import { h, badge, fmtDate, fmtNum, fmtPercent, mdBox, toast, confirmDialog, randomId, errMsg, errorCard, spinner } from '../dom.js';
import { STAGE, STAGE_STATUS, OUTPUT_STATUS, DOC_TYPES, MSG_KINDS, RUN_STATUS, DECISION_STATUS, VIOLATIONS, stageName } from '../labels.js';
import { getLanguage, translate } from '../i18n.js';
import { loadDraft, saveDraft, clearDraft } from '../draft.js';
import { projectLayout } from './project.js';

const CLASS_OPTIONS = [['', 'التصنيف: غير مراجَع'], ['confirmed', 'حقيقة مؤكَّدة'], ['assumption', 'افتراض'], ['suggestion', 'اقتراح']];
const MSG_PLACEHOLDER = {
  interview: 'صحّح فهم المهارة أو أضف أي توضيح…',
  'idea-refine': 'ما رأيك في التصورات والاتجاهات؟ ما الذي تعدّله أو تستبعده؟',
  spec: 'علّق على الافتراضات أو المواصفات…',
  planning: 'علّق على الخطة أو اطلب تعديلها…',
};
const REQ_STATE = { none: '—', pending: 'لم يُرسل', sent: 'أُرسل', failed: 'فشل الإرسال' };
const RES_STATE = { none: 'لم يُستلم', received: 'استُلم', validated: 'اجتاز التحقق', rejected: 'رُفض عند التحقق' };

export async function stagePage(ctx) {
  const { pid, key } = ctx.params;
  const meta = STAGE[key];
  if (!meta) { ctx.root.replaceChildren(h('div', { class: 'card empty' }, h('h1', null, 'مرحلة غير معروفة'), h('a', { class: 'btn', href: `#/p/${pid}` }, 'اللوحة'))); return; }
  const L = await projectLayout(ctx, key);
  if (!L) return;
  const { body, summary } = L;
  const sumStage = summary.stages.find((s) => s.key === key);
  let data = null, timer = null, conversationExpanded = false;
  ctx.onCleanup(() => clearTimeout(timer));

  async function load() {
    const hadRun = !!(data && data.active_run);
    try { data = await api('GET', `/api/projects/${pid}/stages/${key}`); } catch (e) {
      if (ctx.alive()) body.replaceChildren(errorCard(e));
      return;
    }
    if (!ctx.alive()) return;
    if (hadRun && !data.active_run) { ctx.reload(); return; }     // انتهى التشغيل: حدّث الترويسة والتبويبات أيضًا
    paint();
    clearTimeout(timer);
    if (data.active_run) timer = setTimeout(() => ctx.alive() && load(), 1500);
  }

  function paint() {
    const ae = document.activeElement;
    const keep = ae && ae.id && body.contains(ae) ? { id: ae.id, s: ae.selectionStart, e: ae.selectionEnd } : null;
    const y = window.scrollY;
    body.replaceChildren(...sections());
    if (keep) {
      const el = document.getElementById(keep.id);
      if (el) { el.focus({ preventScroll: true }); try { el.setSelectionRange(keep.s, keep.e); } catch { /* ليس حقل نص */ } }
    }
    window.scrollTo(0, y);
  }

  async function startRun(retryOf) {
    try {
      await api('POST', `/api/projects/${pid}/stages/${key}/runs`, retryOf ? { retry_of: retryOf } : {});
      await load();
    } catch (e) { toast(errMsg(e), 'bad'); await load(); }
  }

  // ------------------------------------------------------------ مكوّن الإدخال (مسودة محلية + حفظ مؤكَّد من الخادم)
  function composer({ draftKey, id, placeholder, withClass, sendLabel, rows = 4, send, onSaved }) {
    const d0 = loadDraft(draftKey) || {};
    const ta = h('textarea', { id, rows, dir: 'auto', placeholder, 'aria-describedby': `${id}-st` });
    ta.value = d0.text || '';
    const cls = withClass ? h('select', { id: `${id}-cls`, 'aria-label': 'تصنيف الإجابة' }, CLASS_OPTIONS.map(([v, l]) => h('option', { value: v }, l))) : null;
    if (cls && d0.cls) cls.value = d0.cls;
    const stateEl = h('p', { class: 'save-state', id: `${id}-st`, role: 'status' });
    const btn = h('button', { class: 'btn primary', type: 'button' }, sendLabel);
    const setState = (txt, tone = '') => { stateEl.textContent = txt; stateEl.className = `save-state ${tone}`.trim(); };
    if (d0.text) setState(d0.state === 'failed'
      ? 'لم يؤكد الخادم حفظ هذه الإجابة في المحاولة السابقة. مسودتك باقية في هذا المتصفح فقط — أعد المحاولة (لن تتكرر).'
      : 'مسودة محلية لم تُرسل بعد — ليست محفوظة في الخادم.', 'warn');
    const persist = () => { if (ta.value.trim()) saveDraft(draftKey, { ...(loadDraft(draftKey) || {}), text: ta.value, cls: cls ? cls.value : '' }); else clearDraft(draftKey); };
    ta.addEventListener('input', () => { persist(); setState(ta.value.trim() ? 'مسودة محلية — غير محفوظة في الخادم حتى تضغط إرسال.' : '', ta.value.trim() ? 'warn' : ''); });
    if (cls) cls.addEventListener('change', persist);
    btn.addEventListener('click', async () => {
      const text = ta.value.trim();
      if (!text) { setState('اكتب شيئًا أولًا.', 'bad'); ta.focus(); return; }
      const clsVal = cls ? cls.value : '';
      const sig = `${text}\0${clsVal}`;
      let d = loadDraft(draftKey) || {};
      if (!d.idem || d.sig !== sig) d = { ...d, idem: randomId(), sig };     // نفس المفتاح عند إعادة المحاولة بنفس المحتوى فقط
      d = { ...d, text, cls: clsVal, state: 'sending' };
      saveDraft(draftKey, d);
      btn.disabled = true; ta.readOnly = true;
      setState('جارٍ الحفظ في الخادم…', 'warn');
      try {
        const res = await send({ text, classification: clsVal || null, idempotency_key: d.idem });
        clearDraft(draftKey);
        setState('✓ حُفظت في الخادم.', 'ok');
        await onSaved(res);
      } catch (e) {
        if (e.unconfirmed) {
          saveDraft(draftKey, { ...d, state: 'failed' });
          setState('لم يصل تأكيد من الخادم، فلا تُعدّ محفوظة. مسودتك باقية في هذا المتصفح — أعد المحاولة ولن تتكرر الرسالة.', 'bad');
        } else {
          saveDraft(draftKey, { ...d, state: 'local' });
          setState(errMsg(e), 'bad');
        }
        btn.disabled = false; ta.readOnly = false;
      }
    });
    return h('div', { class: 'stack' }, ta, h('div', { class: 'row wrap' }, cls, btn), stateEl);
  }

  // ------------------------------------------------------------ أقسام الصفحة
  function sections() {
    const st = data.stage;
    const out = [headerCard(st)];
    if (ctx.query?.from && STAGE[ctx.query.from] && st.status === 'active') out.push(transitionCard(ctx.query.from));
    if (key === 'interview' && st.status === 'active' && !data.messages.length) out.push(interviewGuide());
    if (key === 'idea-refine' && st.status === 'active') out.push(ideaPhaseCard(st));
    if (st.status === 'locked') out.push(h('div', { class: 'card tone-info', role: 'status' }, h('p', null, 'هذه المرحلة مقفلة؛ تُفتح تلقائيًا بعد اعتمادك مخرجات المرحلة السابقة ولا يستطيع الوكيل تجاوز ذلك.'),
      meta.n > 1 ? h('a', { class: 'btn sm', href: `#/p/${pid}/stage/${['interview', 'idea-refine', 'spec', 'planning'][meta.n - 2]}` }, 'الانتقال إلى المرحلة السابقة') : null));
    if (st.status === 'active' && !data.ai_ready) out.push(h('div', { class: 'card tone-warn', role: 'alert' }, h('strong', null, 'مفتاح Eden AI غير جاهز. '), 'لا تُرسل المراحل أي طلب قبل إعداد المفتاح والتحقق من نجاح المصادقة. ', h('a', { href: '#/settings/ai' }, 'افتح الإعدادات')));
    const stale = (summary.stale || []).filter((x) => x.stage_key === key);
    if (stale.length) out.push(h('div', { class: 'card tone-warn', role: 'status' }, h('strong', null, 'مخرجات هذه المرحلة قد تكون قديمة بعد تغيير في مرحلة سابقة. '), 'لن يُعاد تنفيذ شيء تلقائيًا. ', stale.map((x) => h('a', { href: `#/p/${pid}/docs/${x.document_id}`, class: 'btn sm' }, x.title))));
    if (data.plan_conflict) out.push(planConflictCard());
    out.push(runCard());
    out.push(conversationCard(st));
    if (st.status === 'active') out.push(...inputCards());
    if (key === 'spec') { const m = modulesCard(st); if (m) out.push(m); }
    out.push(outputsCard(st));
    const dec = decisionsCard();
    if (dec) out.push(dec);
    out.push(approvalCard(st));
    return out;
  }

  function interviewGuide() {
    return h('section', { class: 'card tone-info', 'aria-labelledby': 'interview-guide' },
      h('h2', { id: 'interview-guide' }, 'كيف تعمل المقابلة؟'),
      h('ul', { class: 'list-clean' },
        h('li', null, h('strong', null, 'الهدف: '), 'فهم ما تريد تحقيقه فعلًا قبل تحسين الفكرة أو كتابة المواصفات.'),
        h('li', null, h('strong', null, 'دور المساعد: '), 'يشاركك فرضيته ومستوى ثقته وسبب سؤاله، ويمكنك تصحيح فهمه في أي وقت.'),
        h('li', null, h('strong', null, 'الأسئلة: '), 'سؤال واحد في كل مرة؛ أجب أو صحّح التخمين، ولن يُعاد سؤال أُجيب عنه.'),
        h('li', null, h('strong', null, 'المخرج: '), 'بيان نية بستة عناصر: النتيجة، المستخدم، لماذا الآن، النجاح، القيود، وما هو خارج النطاق.'),
        h('li', null, h('strong', null, 'متى تنتهي؟ '), 'عندما تصل الثقة إلى نحو 95٪ ويعرض المساعد بيان النية. راجعه ثم وافق عليه صراحةً لفتح المرحلة التالية.')));
  }

  function ideaPhaseCard(st) {
    const phases = [
      ['understand_expand', '1. فهم الفكرة وتوسيعها', 'أسئلة توضيحية ثم 5–8 بدائل'],
      ['evaluate_converge', '2. تقييم الاتجاهات', 'مقارنة 2–3 اتجاهات ورأيك فيها'],
      ['sharpen_ship', '3. صقل الفكرة وتسليمها', 'وثيقة التحسين النهائية'],
    ];
    const history = st.runtime?.phase_history || [];
    const current = phases.find(([id]) => !history.includes(id))?.[0] || 'sharpen_ship';
    return h('section', { class: 'card', 'aria-labelledby': 'idea-phases' },
      h('h2', { id: 'idea-phases' }, 'مراحل تحسين الفكرة'),
      h('p', { class: 'muted small' }, 'تُنجز المراحل بالترتيب؛ يتطلب الانتقال تفاعلك مع البدائل ثم الاتجاهات.'),
      h('ol', { class: 'idea-phases list-clean' }, phases.map(([id, title, description]) => {
        const done = history.includes(id), active = !done && id === current;
        return h('li', { class: `idea-phase ${done ? 'done' : active ? 'active' : 'locked'}`, 'aria-current': active ? 'step' : null },
          h('div', { class: 'row between wrap' }, h('strong', null, title), badge(done ? 'مكتملة' : active ? 'الحالية' : 'لاحقًا', done ? 'ok' : active ? 'brand' : '')),
          h('p', { class: 'small muted' }, description));
      })));
  }

  function transitionCard(from) {
    const prev = STAGE[from];
    const prevStage = summary.stages.find((s) => s.key === from);
    const approved = (prevStage?.outputs || []).filter((o) => o.status === 'approved');
    const continueWork = () => {
      if (!data.messages.length) startRun();
      else document.getElementById('cv')?.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' });
    };
    return h('section', { class: 'card tone-ok', role: 'status', 'aria-labelledby': 'stage-transition' },
      h('h2', { id: 'stage-transition' }, `اكتملت ${stageName(from)} واعتمدت مخرجاتها`),
      h('p', null, 'المخرج المعتمد: ', approved.length ? approved.map((o) => translate(DOC_TYPES[o.type] || o.type)).join(getLanguage() === 'en' ? ', ' : '، ') : 'مخرجات المرحلة'),
      h('p', null, `المرحلة التالية: ${stageName(key)}. ${getLanguage() === 'en' ? meta.blurb_en : meta.blurb}`),
      h('button', { class: 'btn primary', type: 'button', disabled: !data.ai_ready || !!data.active_run, onClick: continueWork }, data.messages.length ? 'تابع العمل في المرحلة التالية' : 'ابدأ المرحلة التالية'));
  }

  function headerCard(st) {
    const [stl, tone] = STAGE_STATUS[st.status];
    return h('section', { class: 'card accent', 'aria-labelledby': 'sh' },
      h('div', { class: 'row between wrap' },
        h('div', null, h('h2', { id: 'sh' }, `${meta.n}. ${stageName(key)}`),
          h('p', { class: 'small muted mono' }, `المهارة الأصلية: ${sumStage.skill_id}@${sumStage.skill_version} · commit ${(sumStage.skill_commit || '').slice(0, 7)}`)),
        badge(stl, tone)),
      h('p', { class: 'muted' }, getLanguage() === 'en' ? meta.blurb_en : meta.blurb),
      st.runtime && st.runtime.reopen_reason ? h('p', { class: 'small' }, badge('أُعيد فتحها', 'warn'), ` السبب: ${st.runtime.reopen_reason}`) : null);
  }

  function runStates(r) {
    const req = r.request_status, res = r.response_status;
    return h('div', { class: 'run-states', 'aria-label': 'مراحل الطلب' },
      h('span', { class: 'done' }, 'محفوظ في الخادم ✓'),
      h('span', { class: req === 'sent' ? 'done' : req === 'failed' ? 'fail' : 'now' }, `الإرسال: ${translate(REQ_STATE[req] || req)}`),
      h('span', { class: res === 'validated' || res === 'received' ? 'done' : res === 'rejected' ? 'fail' : 'now' }, `الاستلام: ${translate(RES_STATE[res] || res)}`));
  }

  function runCard() {
    const ar = data.active_run;
    if (ar) {
      return h('section', { class: 'card tone-info', role: 'status', 'aria-live': 'polite' },
        h('div', { class: 'row' }, spinner(), h('strong', null, `المهارة تعمل الآن (${RUN_STATUS[ar.status]?.[0] || ar.status})…`)),
        runStates(ar), ar.repair_count ? h('p', { class: 'small muted' }, `محاولات تصحيح تلقائي: ${ar.repair_count}`) : null,
        h('p', { class: 'small muted' }, 'يمكنك إغلاق الصفحة؛ كل ما أرسلته محفوظ في الخادم وسيتابع التشغيل.'));
    }
    const last = data.runs && data.runs[0];
    if (!last) return h('div');
    const [rl, rt] = RUN_STATUS[last.status] || [last.status, ''];
    const failed = last.status === 'failed' || last.status === 'interrupted';
    const v = last.validation || {};
    const errs = (v.errors || []).map((e) => e.message || e.code).filter(Boolean);
    return h('details', { class: failed ? 'card tone-bad' : 'card flat', open: failed },
      h('summary', null, `آخر تشغيل للمهارة: `, badge(rl, rt)),
      h('div', { class: 'stack' },
        h('dl', { class: 'kv small' },
          h('dt', null, 'النموذج'), h('dd', { class: 'mono' }, last.model || '—'),
          h('dt', null, 'الاستهلاك'), h('dd', null, last.usage && last.usage.total_tokens ? `${fmtNum(last.usage.total_tokens)} رمز` : '—'),
          h('dt', null, 'بدأ'), h('dd', null, fmtDate(last.started_at || last.created_at)),
          h('dt', null, 'انتهى'), h('dd', null, fmtDate(last.finished_at))),
        runStates(last),
        failed ? h('p', null, last.error_message || last.error_code) : null,
        errs.length ? h('ul', { class: 'small' }, errs.slice(0, 8).map((m) => h('li', { dir: 'auto' }, m))) : null,
        failed ? h('p', { class: 'small' }, 'لم يضع شيء: إجابتك ورسائلك محفوظة في الخادم، ويمكنك إعادة المحاولة.') : null,
        failed && data.stage.status === 'active' ? h('button', { class: 'btn primary sm', type: 'button', onClick: () => startRun(last.id) }, 'إعادة المحاولة') : null));
  }

  function planConflictCard() {
    const resolve = async (decision) => {
      const ok = await confirmDialog({
        title: decision === 'replace' ? 'استبدال الخطة الحالية؟' : 'إبقاء الخطة الحالية؟',
        message: decision === 'replace' ? 'ستُنشأ نسخة جديدة من الخطة وتبقى النسخة السابقة محفوظة في الإصدارات.' : 'سيُتجاهل المقترح الجديد ولن يُغيَّر شيء في الخطة الحالية.',
        confirmText: decision === 'replace' ? 'استبدال' : 'إبقاء',
      });
      if (!ok) return;
      try { await api('POST', `/api/projects/${pid}/plan-conflict`, { decision }); toast('سُجّل قرارك', 'ok'); ctx.reload(); } catch (e) { toast(errMsg(e), 'bad'); }
    };
    return h('section', { class: 'card tone-warn', role: 'alert' }, h('h2', null, 'تعارض مع خطة سابقة غير مكتملة'),
      h('p', null, 'توجد خطة معتمدة فيها مهام غير منجزة، وقد اقترحت المهارة خطة جديدة. لا تُستبدل الخطة الموجودة دون قرارك.'),
      h('div', { class: 'row wrap' }, h('button', { class: 'btn danger', type: 'button', onClick: () => resolve('replace') }, 'استبدال بالخطة الجديدة'),
        h('button', { class: 'btn', type: 'button', onClick: () => resolve('keep') }, 'إبقاء الخطة الحالية')));
  }

  function renderMessage(m, compact = false) {
    const isAsst = m.role === 'assistant';
    const meta = m.meta || {};
    const hyp = meta.hypothesis;
    const children = [
      h('div', { class: 'meta' }, h('span', { class: 'who' }, isAsst ? 'المهارة (المساعد)' : 'أنت'), badge(MSG_KINDS[m.kind] || m.kind), h('span', null, fmtDate(m.created_at))),
      mdBox(m.content),
    ];
    if (isAsst && hyp && hyp.text) {
      children.push(h('div', { class: 'hyp' }, h('strong', null, 'الفرضية الحالية: '), hyp.text,
        typeof hyp.confidence === 'number' ? h('div', { class: 'conf' }, h('span', null, `الثقة: ${fmtPercent(hyp.confidence)}`), h('progress', { max: 100, value: hyp.confidence, 'aria-label': 'مستوى الثقة' })) : null,
        hyp.reason ? h('div', { class: 'small' }, `سبب عدم اليقين: ${hyp.reason}`) : null));
    }
    if (isAsst && meta.analysis) children.push(h('p', { class: 'small muted' }, `تحليل الإجابة: ${meta.analysis}`));
    if (isAsst && meta.contradictions && meta.contradictions.length) children.push(h('div', { class: 'hyp' }, h('strong', null, 'تناقضات مكتشفة:'), h('ul', null, meta.contradictions.map((c) => h('li', { dir: 'auto' }, c)))));
    if (isAsst && meta.violations && meta.violations.length) children.push(h('p', { class: 'small muted' }, [...new Set(meta.violations)].map((v) => VIOLATIONS[v] || v).join(' ')));
    return h('article', { class: `msg ${m.role}${compact ? ' compact' : ''}`, id: compact ? null : `m-${m.id}` }, children);
  }

  function conversationCard(st) {
    const msgs = data.messages;
    const sec = h('section', { class: 'card', 'aria-labelledby': 'cv' }, h('h2', { id: 'cv' }, 'سجل المحادثة'));
    if (!msgs.length) {
      sec.append(h('div', { class: 'empty' }, h('p', null, st.status === 'active' ? 'لم تبدأ هذه المرحلة بعد.' : 'لا محادثة في هذه المرحلة بعد.'),
        st.status === 'active' ? h('button', { class: 'btn primary', type: 'button', disabled: !data.ai_ready || !!data.active_run, onClick: () => startRun() }, key === 'interview' ? 'ابدأ المقابلة' : 'ابدأ المرحلة') : null));
      return sec;
    }
    const latestAssistant = [...msgs].reverse().find((m) => m.role === 'assistant');
    const history = h('details', { class: 'conversation-history', open: conversationExpanded },
      h('summary', null,
        h('strong', null, `المحادثة كاملة · ${fmtNum(msgs.length)} رسالة`),
        h('span', { class: 'small muted' }, 'اضغط لعرض سجل الرسائل السابق')),
      h('div', { class: 'thread', role: 'log' }, msgs.map((m) => renderMessage(m))));
    history.addEventListener('toggle', () => { conversationExpanded = history.open; });
    sec.append(history,
      latestAssistant ? h('div', { class: 'conversation-latest', 'aria-label': 'آخر رسالة من المساعد' }, renderMessage(latestAssistant, true))
        : h('p', { class: 'muted conversation-latest' }, 'لم تصل رسالة من المساعد بعد.'));
    const last = msgs[msgs.length - 1];
    if (st.status === 'active' && !data.active_run && last.role === 'user' && !(data.runs[0] && ['failed', 'interrupted'].includes(data.runs[0].status))) {
      sec.append(h('div', { class: 'card tone-info' }, h('p', null, 'رسالتك محفوظة في الخادم، ولم تُسجَّل استجابة المهارة لها بعد.'),
        h('button', { class: 'btn primary sm', type: 'button', disabled: !data.ai_ready, onClick: () => startRun() }, 'اطلب ردّ المهارة')));
    }
    return sec;
  }

  function inputCards() {
    const out = [];
    const pending = data.questions.filter((q) => q.status === 'pending');
    pending.forEach((q, i) => {
      out.push(h('article', { class: 'card qcard', 'aria-labelledby': `q-${q.id}` },
        h('div', { class: 'row between wrap' }, h('h3', { id: `q-${q.id}` }, pending.length > 1 ? `سؤال ${fmtNum(i + 1)} من ${fmtNum(pending.length)}` : 'سؤال المهارة'), badge('بانتظار إجابتك', 'warn')),
        h('div', { dir: 'auto' }, mdBox(q.question_text)),
        q.guess ? h('div', { class: 'guess' }, h('strong', null, 'تخمين المساعد (صحّحه إن كان خاطئًا): '), q.guess) : null,
        q.reason ? h('p', { class: 'small muted' }, `لماذا أسأل: ${q.reason}`) : null,
        composer({
          draftKey: `answer:${q.id}`, id: `ans-${q.id}`, placeholder: 'اكتب إجابتك بكلماتك أنت، لا بما تظن أنه ينبغي أن تقوله…', withClass: true, sendLabel: 'حفظ الإجابة وإرسالها للمهارة',
          send: (p) => api('POST', `/api/projects/${pid}/questions/${q.id}/answers`, { text: p.text, classification: p.classification, idempotency_key: p.idempotency_key }),
          onSaved: async (res) => {
            if (res.run_error) toast(`حُفظت إجابتك، لكن تعذّر تشغيل المهارة: ${res.run_error.message}`, 'warn');
            else if (res.auto_run === 'pending_questions_remain') toast('حُفظت إجابتك. أجب عن بقية الأسئلة لتتابع المهارة.', 'ok');
            else toast('حُفظت إجابتك في الخادم', 'ok');
            if (res.impact && res.impact.affected_documents && res.impact.affected_documents.length) toast(res.impact.summary, 'warn');
            await load();
          },
        }),
        h('p', null, h('button', { class: 'btn sm ghost', type: 'button', onClick: async () => { try { await api('POST', `/api/projects/${pid}/questions/${q.id}/skip`, {}); await load(); } catch (e) { toast(errMsg(e), 'bad'); } } }, 'تخطّي هذا السؤال'))));
    });
    if (data.messages.length) {
      out.push(h('section', { class: 'card', 'aria-labelledby': 'msg-h' }, h('h2', { id: 'msg-h' }, 'رسالة حرّة إلى المهارة'),
        h('p', { class: 'hint' }, 'تُحفظ رسالتك في الخادم أولًا، ثم تُرسل إلى المهارة. لا يتقدم المشروع من هذه المرحلة إلا باعتمادك.'),
        composer({
          draftKey: `message:${pid}:${key}`, id: 'free-msg', placeholder: MSG_PLACEHOLDER[key], withClass: false, sendLabel: 'إرسال الرسالة',
          send: (p) => api('POST', `/api/projects/${pid}/stages/${key}/messages`, { text: p.text, idempotency_key: p.idempotency_key }),
          onSaved: async (res) => { toast(res.run_error ? `حُفظت رسالتك، لكن تعذّر تشغيل المهارة: ${res.run_error.message}` : 'حُفظت رسالتك في الخادم', res.run_error ? 'warn' : 'ok'); await load(); },
        })));
    }
    return out;
  }

  function modulesCard(st) {
    const rt = st.runtime || {};
    if (!rt.decomposition) return null;
    const mods = rt.modules && rt.modules.length ? rt.modules : (rt.modules_preview || []);
    const mapDoc = data.documents.find((d) => d.document_type === 'capability_map');
    const approveMap = async () => {
      const ok = await confirmDialog({ title: 'اعتماد خريطة القدرات؟', message: 'بعد الاعتماد تُكتب مواصفات كل وحدة وفق هذه الحدود والاعتماديات.', confirmText: 'اعتماد الخريطة' });
      if (!ok) return;
      try { await api('POST', `/api/projects/${pid}/capability-map/approve`, { explicit: true }); toast('اعتُمدت خريطة القدرات', 'ok'); await load(); } catch (e) { toast(errMsg(e), 'bad'); }
    };
    const cont = async () => {
      try {
        const r = await api('POST', `/api/projects/${pid}/stages/${key}/messages`, { text: 'اعتمدتُ خريطة القدرات، تابع كتابة المواصفات التفصيلية.', idempotency_key: randomId() });
        if (r.run_error) toast(r.run_error.message, 'warn');
        await load();
      } catch (e) { toast(errMsg(e), 'bad'); }
    };
    return h('section', { class: 'card', 'aria-labelledby': 'mods' }, h('h2', { id: 'mods' }, 'تقسيم المشروع إلى وحدات'),
      mods.length ? h('div', { class: 'table-wrap' }, h('table', null, h('thead', null, h('tr', null, ['الوحدة', 'المسؤولية', 'تعتمد على'].map((t) => h('th', null, t)))),
        h('tbody', null, mods.map((m) => h('tr', null, h('td', { class: 'mono' }, m.id), h('td', { dir: 'auto' }, m.responsibility), h('td', { class: 'mono' }, (m.depends_on || []).join('، ') || '—')))))) : null,
      h('p', null, 'حالة الخريطة: ', badge(rt.map_status === 'approved' ? 'معتمدة' : rt.map_status === 'proposed' ? 'مقترحة — تنتظر اعتمادك' : 'لم تُقترح بعد', rt.map_status === 'approved' ? 'ok' : 'warn')),
      st.status === 'active' && rt.map_status === 'proposed' && mapDoc ? h('button', { class: 'btn primary', type: 'button', onClick: approveMap }, 'اعتماد خريطة القدرات') : null,
      st.status === 'active' && rt.map_status === 'approved' && data.output_status !== 'review' && !data.active_run && data.ai_ready
        ? h('p', null, h('button', { class: 'btn', type: 'button', onClick: cont }, 'تابع كتابة المواصفات التفصيلية')) : null);
  }

  function outputsCard(st) {
    const sec = h('section', { class: 'card', 'aria-labelledby': 'out' }, h('h2', { id: 'out' }, 'المخرجات'));
    const [ol, ot] = OUTPUT_STATUS[data.output_status] || [data.output_status, ''];
    sec.append(h('p', null, 'حالة مخرجات المرحلة: ', badge(ol, ot)),
      h('ul', { class: 'list-clean small' }, (data.outputs || []).map((o) => h('li', null, `${DOC_TYPES[o.type] || o.type}${o.module_id ? ` (${o.module_id})` : ''}: `, badge(OUTPUT_STATUS[o.status]?.[0] || o.status, OUTPUT_STATUS[o.status]?.[1] || '')))));
    if (!data.documents.length) { sec.append(h('p', { class: 'muted' }, 'لم تُنتج وثائق بعد.')); return sec; }
    for (const d of data.documents) {
      const cur = d.current;
      const reopenedApproved = st.status === 'active' && st.runtime?.reopened_at && cur && cur.approval_status === 'approved';
      sec.append(h('details', { class: 'card flat', open: cur && ['review', 'draft'].includes(cur.approval_status) },
        h('summary', null, d.title, ' ', cur ? badge(`v${cur.version_number}`) : null, ' ', cur ? badge(OUTPUT_STATUS[cur.approval_status]?.[0] || cur.approval_status, OUTPUT_STATUS[cur.approval_status]?.[1] || '') : null,
          ' ', h('span', { class: 'mono small muted' }, d.file_path)),
        reopenedApproved ? h('div', { class: 'card tone-warn', role: 'status' },
          h('strong', null, 'هذا إصدار معتمد سابقًا. '),
          'إعادة فتح المرحلة لا تغيّر الاعتماد أو سجلّه. أنشئ إصدارًا جديدًا لتحرير الوثيقة وإرسالها للمراجعة قبل اعتماد المرحلة مرة أخرى. ',
          h('a', { class: 'btn sm', href: `#/p/${pid}/docs/${d.id}?edit=1` }, 'تحرير إصدار جديد')) : null,
        d.content ? mdBox(d.content) : h('p', { class: 'muted' }, 'لا محتوى.'),
        h('p', { class: 'row wrap' }, h('a', { class: 'btn sm', href: `#/p/${pid}/docs/${d.id}` }, 'فتح وتحرير الإصدارات'),
          cur && cur.approval_status === 'draft' ? h('span', { class: 'small muted' }, 'مسودة: افتحها لتحريرها وإرسالها للمراجعة بعد اجتياز التحقق.') : null)));
    }
    return sec;
  }

  function decisionsCard() {
    const ds = data.decisions || [];
    if (!ds.length) return null;
    const act = async (id, what) => { try { await api('POST', `/api/projects/${pid}/decisions/${id}/${what}`, {}); await load(); } catch (e) { toast(errMsg(e), 'bad'); } };
    return h('section', { class: 'card', 'aria-labelledby': 'dc' }, h('h2', { id: 'dc' }, 'القرارات المقترحة في هذه المرحلة'),
      h('ul', { class: 'list-clean' }, ds.map((d) => h('li', null, h('strong', null, d.title), ' ', badge(DECISION_STATUS[d.status]?.[0] || d.status, DECISION_STATUS[d.status]?.[1] || ''),
        h('div', { dir: 'auto' }, d.description), d.rationale ? h('div', { class: 'small muted', dir: 'auto' }, `السبب: ${d.rationale}`) : null,
        d.status === 'proposed' ? h('div', { class: 'row' }, h('button', { class: 'btn sm', type: 'button', onClick: () => act(d.id, 'approve') }, 'اعتماد'), h('button', { class: 'btn sm ghost', type: 'button', onClick: () => act(d.id, 'reject') }, 'رفض')) : null))),
      h('p', { class: 'hint' }, 'القرارات المقترحة تصبح معتمدة تلقائيًا عند اعتماد المرحلة، ما لم ترفضها هنا.'));
  }

  function approvalCard(st) {
    if (st.status === 'completed') return completedCard(st);
    if (st.status !== 'active') return h('div');
    const blockers = data.blockers || [];
    const ready = data.output_status === 'review' && !data.active_run;
    const lastStage = key === 'planning';
    const chk = h('input', { type: 'checkbox', id: 'ok-chk' });
    const note = h('input', { type: 'text', id: 'ok-note', maxlength: 500, placeholder: 'ملاحظة اختيارية تُسجَّل مع الاعتماد' });
    const err = h('div', { role: 'alert' });
    const btn = h('button', { class: 'btn primary', type: 'button', disabled: true }, lastStage ? 'اعتماد الخطة وإكمال المشروع' : 'اعتماد المرحلة والانتقال إلى التالية');
    const sync = () => { btn.disabled = !(chk.checked && ready && !blockers.length); };
    chk.addEventListener('change', sync);
    btn.addEventListener('click', async () => {
      const ok = await confirmDialog({ title: 'اعتماد نهائي', message: 'سيُحفظ الإصدار النهائي ويُسجَّل الاعتماد وتُفعَّل المرحلة التالية. تستطيع لاحقًا إعادة فتح المرحلة بسبب مكتوب.', confirmText: 'اعتمد' });
      if (!ok) return;
      btn.disabled = true; err.replaceChildren();
      try {
        const r = await api('POST', `/api/projects/${pid}/stages/${key}/approve`, { explicit: true, note: note.value.trim() });
        toast(r.project_completed ? 'اكتمل المشروع وأصبح جاهزًا للتصدير 🎉' : `اعتُمدت المرحلة. فُتحت: ${stageName(r.next_stage)}`, 'ok');
        ctx.navigate(r.next_stage ? `/p/${pid}/stage/${r.next_stage}?from=${key}` : `/p/${pid}`);
      } catch (e) {
        const bl = e.details && e.details.blockers;
        err.replaceChildren(h('div', { class: 'card tone-bad' }, h('p', null, errMsg(e)), bl ? h('ul', null, bl.map((b) => h('li', null, b))) : null));
        sync();
      }
    });
    const unmet = [];
    if (data.active_run) unmet.push('هناك تشغيل قيد التنفيذ.');
    else if (data.output_status !== 'review' && !(data.blockers || []).some((b) => b.includes('إصدار معتمد سابقًا')))
      unmet.push('المخرجات المطلوبة لم تصل بعد إلى حالة «قيد المراجعة» (يجب أن تجتاز التحقق).');
    return h('section', { class: 'card accent', 'aria-labelledby': 'ap' }, h('h2', { id: 'ap' }, 'اعتماد المرحلة'),
      h('p', null, 'لا ينتقل المشروع إلى المرحلة التالية إلا باعتمادك الصريح. الصمت أو عبارة عامة في المحادثة لا تُعدّ اعتمادًا.'),
      [...unmet, ...blockers].length ? h('div', { class: 'card tone-warn' }, h('strong', null, 'ما زال ينقص:'), h('ul', null, [...unmet, ...blockers].map((b) => h('li', null, b)))) : null,
      h('div', { class: 'field' }, h('label', { for: 'ok-note' }, 'ملاحظة الاعتماد'), note),
      h('div', { class: 'row' }, chk, h('label', { for: 'ok-chk' }, 'راجعتُ المخرجات أعلاه وأوافق عليها صراحةً.')),
      err, h('p', null, btn));
  }

  function completedCard(st) {
    const reason = h('input', { type: 'text', id: 'rs', maxlength: 500, placeholder: 'سبب العودة (مطلوب)' });
    const btn = h('button', { class: 'btn danger sm', type: 'button' }, 'إعادة فتح المرحلة');
    btn.addEventListener('click', async () => {
      if (reason.value.trim().length < 3) { toast('اكتب سبب العودة أولًا.', 'warn'); reason.focus(); return; }
      const ok = await confirmDialog({ title: 'إعادة فتح المرحلة؟', message: 'ستُقفل المراحل اللاحقة مؤقتًا، ولا يُحذف أي إصدار معتمد. ستظهر المخرجات اللاحقة المتأثرة كـ«قد تكون قديمة».', confirmText: 'إعادة الفتح', danger: true });
      if (!ok) return;
      try { await api('POST', `/api/projects/${pid}/stages/${key}/reopen`, { reason: reason.value.trim() }); toast('أُعيد فتح المرحلة', 'ok'); ctx.reload(); } catch (e) { toast(errMsg(e), 'bad'); }
    });
    return h('section', { class: 'card tone-ok', 'aria-labelledby': 'cm' }, h('h2', { id: 'cm' }, 'المرحلة مكتملة ومعتمدة'),
      h('p', null, `اكتملت في ${fmtDate(st.completed_at)}. تظل الإصدارات المعتمدة محفوظة دائمًا.`),
      h('details', null, h('summary', null, 'العودة إلى هذه المرحلة'), h('div', { class: 'stack' }, h('label', { for: 'rs' }, 'سبب العودة'), reason, btn)));
  }

  body.replaceChildren(h('div', { class: 'empty', role: 'status' }, spinner(), h('p', null, 'جارٍ استعادة حالة المرحلة من الخادم…')));
  await load();
}
