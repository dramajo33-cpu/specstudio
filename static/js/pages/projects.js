import { api } from '../api.js';
import { h, badge, fmtDate, fmtNum, fmtPercent, errorCard, errMsg, toast, rawText } from '../dom.js';
import { STAGES, PROJECT_STATUS, stageName, stageDescription } from '../labels.js';

export async function projectsPage(ctx) {
  ctx.setTitle('المشاريع');
  const [{ projects }, ai] = await Promise.all([api('GET', '/api/projects'), api('GET', '/api/ai/settings').catch(() => null)]);
  if (!ctx.alive()) return;

  const importInput = h('input', { type: 'file', accept: '.zip,application/zip', class: 'sr-only', id: 'imp', tabindex: '-1' });
  importInput.addEventListener('change', async () => {
    const f = importInput.files[0];
    if (!f) return;
    try {
      const r = await api('POST', '/api/projects/import', f);
      toast(`استُعيد المشروع «${r.name}»`, 'ok');
      ctx.navigate(`/p/${r.project_id}`);
    } catch (e) { toast(errMsg(e), 'bad'); }
    importInput.value = '';
  });

  const cards = projects.map((p) => {
    const cur = p.current_stage;
    const [stLabel, stTone] = PROJECT_STATUS[p.status] || [p.status, ''];
    return h('article', { class: 'card flat stack', 'aria-labelledby': `pn-${p.id}` },
      h('div', { class: 'row between wrap' }, h('h2', { id: `pn-${p.id}` }, rawText(p.name)), badge(stLabel, stTone)),
      h('div', null,
        h('div', { class: 'row between small' }, h('span', { class: 'muted' }, 'التقدم الفعلي'), h('span', { class: 'pct' }, fmtPercent(p.progress, 1))),
        h('progress', { max: 100, value: p.progress, 'aria-label': `تقدم ${p.name}` })),
      h('p', { class: 'small muted' }, cur ? `المرحلة الحالية: ${stageName(cur)}` : 'كل المراحل مكتملة'),
      h('p', { class: 'small' }, (p.next_step || '')),
      p.blockers && p.blockers.length ? h('p', { class: 'small' }, badge(`${p.blockers.length} عائق`, 'warn')) : null,
      h('p', { class: 'small muted' }, `آخر تحديث: ${fmtDate(p.updated_at)}`),
      h('div', { class: 'row wrap' },
        h('a', { class: 'btn primary sm', href: cur ? `#/p/${p.id}/stage/${cur}` : `#/p/${p.id}` }, p.status === 'completed' ? 'فتح المشروع' : 'متابعة'),
        h('a', { class: 'btn sm', href: `#/p/${p.id}` }, 'لوحة المشروع'),
        h('a', { class: 'btn sm', href: `#/p/${p.id}/docs` }, 'الوثائق'),
        h('a', { class: 'btn sm', href: `#/p/${p.id}/qa` }, 'الأسئلة والأجوبة'),
        h('a', { class: 'btn sm', href: `#/p/${p.id}/decisions` }, 'القرارات'),
        h('a', { class: 'btn sm', href: `/api/projects/${p.id}/export`, download: '' }, 'تصدير ZIP')));
  });

  ctx.root.replaceChildren(
    h('div', { class: 'row between wrap' }, h('h1', null, 'مشاريعي'),
      h('div', { class: 'row wrap' },
        h('label', { class: 'btn', for: 'imp' }, 'استعادة من ZIP'), importInput,
        h('a', { class: 'btn primary', href: '#/new' }, '+ مشروع جديد'))),
    ai && !ai.ready ? h('div', { class: 'card tone-warn', role: 'status' }, h('strong', null, 'مفتاح Eden AI غير مُعدّ. '),
      'لا تستطيع المراحل الأربع إرسال أي طلب ذكاء اصطناعي قبل إضافة المفتاح والتحقق من نجاح المصادقة. ',
      h('a', { href: '#/settings/ai' }, 'افتح صفحة الإعدادات')) : null,
    projects.length ? h('div', { class: 'grid' }, cards)
      : h('div', { class: 'card empty' }, h('h2', null, 'لا توجد مشاريع بعد'), h('p', null, 'ابدأ بفكرتك الأولية، وسنحوّلها معًا عبر أربع مراحل إلى خطة تنفيذ.'),
        h('a', { class: 'btn primary', href: '#/new' }, 'إنشاء أول مشروع')),
    h('section', { 'aria-labelledby': 'how' }, h('h2', { id: 'how' }, 'رحلة المشروع'),
      h('ol', { class: 'grid stages list-clean' }, STAGES.map((s) => h('li', { class: 'card flat' }, h('strong', null, `${s.n}. ${stageName(s.key)}`), h('p', { class: 'small muted' }, stageDescription(s.key)))))));
}

export async function createPage(ctx) {
  ctx.setTitle('مشروع جديد');
  const name = h('input', { id: 'pn', type: 'text', required: true, maxlength: 200, autocomplete: 'off' });
  const idea = h('textarea', { id: 'pi', required: true, maxlength: 20000, rows: 8, dir: 'auto', placeholder: 'اكتب فكرتك كما تخطر لك، حتى لو كانت غير مكتملة.' });
  const err = h('p', { class: 'save-state bad', role: 'alert' });
  const btn = h('button', { class: 'btn primary', type: 'submit' }, 'إنشاء وبدء المقابلة');
  ctx.root.replaceChildren(h('h1', null, 'مشروع جديد'),
    h('form', {
      class: 'card stack', onSubmit: async (e) => {
        e.preventDefault(); btn.disabled = true; err.textContent = '';
        try {
          const r = await api('POST', '/api/projects', { name: name.value.trim(), initial_idea: idea.value.trim() });
          ctx.navigate(`/p/${r.project.id}/stage/interview`);
        } catch (er) { err.textContent = errMsg(er); btn.disabled = false; }
      },
    },
      h('p', { class: 'muted' }, 'نطلب منك شيئين فقط: الاسم والفكرة الأولية. لا أسئلة تقنية الآن؛ ستسألك مرحلة المقابلة بما يلزم، سؤالًا واحدًا في كل مرة.'),
      h('div', { class: 'field' }, h('label', { for: 'pn' }, 'اسم المشروع'), name),
      h('div', { class: 'field' }, h('label', { for: 'pi' }, 'الفكرة الأولية'), idea),
      err, h('div', { class: 'row' }, btn, h('a', { class: 'btn', href: '#/' }, 'إلغاء'))));
  name.focus();
}
