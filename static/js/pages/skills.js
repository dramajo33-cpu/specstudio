import { api } from '../api.js';
import { h, badge, fmtDate, fmtNum, viewDialog, toast, errMsg, rawText } from '../dom.js';
import { stageName, STAGE } from '../labels.js';

const ROLE_AR = { skill: 'تعليمات المهارة', reference: 'مرجع', resource: 'مورد', example: 'أمثلة', script: 'سكربت (بيانات خاملة)' };

export async function skillsPage(ctx) {
  ctx.setTitle('مكتبة المهارات');
  const pid = ctx.query.project;
  const r = await api('GET', `/api/skills${pid ? `?project=${encodeURIComponent(pid)}` : ''}`);
  if (!ctx.alive()) return;

  const view = async (s, f) => {
    try {
      const x = await api('GET', `/api/skills/${s.skill_id}/file?version=${encodeURIComponent(s.version)}&path=${encodeURIComponent(f.path)}`);
      viewDialog(`${s.skill_id} / ${f.path}`, h('div', { class: 'stack' },
        x.inert ? h('p', { class: 'badge warn' }, 'سكربت مخزَّن كبيانات غير موثوقة: لا يُنفَّذ أبدًا من هذا الموقع.') : h('p', { class: 'small muted' }, 'النص الأصلي كما هو في المستودع، دون تعديل.'),
        h('pre', { dir: 'ltr' }, rawText(x.content))));
    } catch (e) { toast(errMsg(e), 'bad'); }
  };

  const used = r.used_by_project || [];
  ctx.root.replaceChildren(
    h('h1', null, 'مكتبة المهارات'),
    h('p', { class: 'muted' }, 'المهارات الأربع الأصلية مثبّتة على Commit محدد، مع بصمات SHA-256 تُتحقق منها قبل كل تشغيل. لا تُنفَّذ سكربتاتها ولا تُعدَّل تعليماتها.'),
    used.length ? h('div', { class: 'card tone-info' }, h('strong', null, 'المهارات التي أنتجت مخرجات هذا المشروع:'),
      h('ul', null, used.map((u) => h('li', null, `${stageName(u.stage_key)} ← `, h('span', { class: 'mono' }, `${u.skill_id}@${u.version}`))))) : null,
    h('div', { class: 'grid' }, r.skills.map((s) => {
      const repo = s.source_repository;
      return h('article', { class: 'card flat stack', 'aria-labelledby': `s-${s.skill_id}` },
        h('div', { class: 'row between wrap' }, h('h2', { id: `s-${s.skill_id}`, class: 'mono' }, s.skill_id), h('div', { class: 'row' }, s.active ? badge('الإصدار النشط', 'brand') : badge('إصدار محفوظ'), s.integrity_ok ? badge('سلامة الملفات ✓', 'ok') : badge('فشل التحقق', 'bad'))),
        h('p', { class: 'small', dir: 'auto' }, rawText(s.description)),
        h('dl', { class: 'kv small' },
          h('dt', null, 'الإصدار'), h('dd', { class: 'mono' }, s.version),
          h('dt', null, 'المصدر'), h('dd', null, h('a', { href: repo, target: '_blank', rel: 'noopener noreferrer' }, repo.replace('https://', ''))),
          h('dt', null, 'Commit'), h('dd', null, h('a', { class: 'mono', href: `${repo}/commit/${s.source_commit}`, target: '_blank', rel: 'noopener noreferrer' }, s.source_commit.slice(0, 12))),
          h('dt', null, 'المسار'), h('dd', { class: 'mono' }, s.source_path),
          h('dt', null, 'الترخيص'), h('dd', null, typeof s.license === 'string' ? s.license : (s.license && (s.license.spdx || s.license.name)) || '—'),
          h('dt', null, 'استُوردت'), h('dd', null, fmtDate(s.imported_at)),
          h('dt', null, 'بصمة المهارة'), h('dd', { class: 'mono' }, (s.checksum || '').slice(0, 24) + '…'),
          h('dt', null, 'اعتماديات'), h('dd', { class: 'mono' }, (Array.isArray(s.dependencies) ? s.dependencies : (s.dependencies && s.dependencies.resolvedResources) || []).join('، ') || '—')),
        s.problems && s.problems.length ? h('div', { class: 'card tone-bad' }, h('ul', null, s.problems.map((p) => h('li', null, String(p))))) : null,
        h('details', null, h('summary', null, `الملفات (${fmtNum(s.files.length)})`),
          h('div', { class: 'table-wrap' }, h('table', null, h('thead', null, h('tr', null, ['الملف', 'الدور', 'الحجم', 'SHA-256', ''].map((t) => h('th', null, t)))),
            h('tbody', null, s.files.map((f) => h('tr', null, h('td', { class: 'mono small' }, f.path), h('td', null, ROLE_AR[f.role] || f.role), h('td', null, `${fmtNum(f.size)} بايت`),
              h('td', { class: 'mono small' }, `${f.sha256.slice(0, 12)}… `, f.ok ? '✓' : '✗'), h('td', null, h('button', { class: 'btn sm', type: 'button', onClick: () => view(s, f) }, 'عرض'))))))))
      );
    })));
}
