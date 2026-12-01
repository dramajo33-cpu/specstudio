// نقطة الدخول: فحص الجلسة → قشرة التطبيق → موجّه hash. الحالة تُعاد من الخادم عند كل فتح/تحديث.
import { api, setCsrf } from './api.js';
import { h, $, loadingBlock, errorCard, toast, rawText } from './dom.js';
import { renderAuth } from './pages/auth.js';
import { getLanguage, toggleLanguage, translate } from './i18n.js';

const app = document.getElementById('app');
let session = null;           // { user, csrf }
let aiReady = null;           // يُحدَّث عند تغيّر إعدادات المزوّد
let renderId = 0;
let cleanups = [];
let lastPath = null;

const ROUTES = [];
function route(pattern, loader) {
  const keys = [];
  const re = new RegExp('^' + pattern.replace(/:(\w+)/g, (_, k) => { keys.push(k); return '([^/]+)'; }) + '/?$');
  ROUTES.push({ re, keys, loader });
}
route('/', () => import('./pages/projects.js').then((m) => m.projectsPage));
route('/new', () => import('./pages/projects.js').then((m) => m.createPage));
route('/p/:pid', () => import('./pages/project.js').then((m) => m.dashboardPage));
route('/p/:pid/stage/:key', () => import('./pages/stage.js').then((m) => m.stagePage));
route('/p/:pid/docs', () => import('./pages/docs.js').then((m) => m.docsPage));
route('/p/:pid/docs/:did', () => import('./pages/docs.js').then((m) => m.docPage));
route('/p/:pid/qa', () => import('./pages/qa.js').then((m) => m.qaPage));
route('/p/:pid/decisions', () => import('./pages/decisions.js').then((m) => m.decisionsPage));
route('/skills', () => import('./pages/skills.js').then((m) => m.skillsPage));
route('/settings/ai', () => import('./pages/ai.js').then((m) => m.aiPage));
route('/transfer', () => import('./pages/transfer.js').then((m) => m.transferPage));

export function navigate(path) { location.hash = '#' + path; }

function parseHash() {
  const raw = location.hash.replace(/^#/, '') || '/';
  const [path, qs] = raw.split('?');
  const query = Object.fromEntries(new URLSearchParams(qs || ''));
  return { path: path || '/', query };
}

// ---------------------------------------------------------------- shell
function navLink(href, label, path) {
  const current = href === '#/' ? (path === '/' || path === '/new' || path.startsWith('/p/')) : path.startsWith(href.slice(1));
  return h('a', { href, 'aria-current': current ? 'page' : null }, label);
}

function buildShell() {
  const main = h('main', { id: 'main', tabindex: '-1' });
  const nav = h('nav', { class: 'main-nav', 'aria-label': 'التنقل الرئيسي', id: 'main-nav' });
  const header = h('header', { class: 'app-header' }, h('div', { class: 'inner' },
    h('a', { class: 'brand', href: '#/' }, h('span', { class: 'mark', 'aria-hidden': 'true' }, 'S'), 'استوديو المواصفات'),
    nav,
    h('div', { class: 'userbox' }, h('button', { id: 'language-switch', class: 'btn sm lang-switch', type: 'button', onClick: toggleLanguage, 'aria-label': 'تغيير اللغة' }, rawText(getLanguage() === 'ar' ? 'English' : 'العربية')),
      h('span', null, rawText(session.user.display_name || session.user.username)),
      h('button', { class: 'btn sm ghost', type: 'button', onClick: logout }, 'خروج'))));
  app.replaceChildren(header, main);
  return { main, nav };
}

function paintNav(path) {
  const nav = $('#main-nav');
  if (!nav) return;
  nav.replaceChildren(
    navLink('#/', 'المشاريع', path),
    navLink('#/skills', 'مكتبة المهارات', path),
    navLink('#/settings/ai', aiReady === false ? 'إعدادات الذكاء الاصطناعي ⚠' : 'إعدادات الذكاء الاصطناعي', path),
    navLink('#/transfer', 'التصدير والاستيراد', path));
}

function captureFormState() {
  const root = $('#main');
  if (!root) return null;
  const controls = [...root.querySelectorAll('input, textarea, select')];
  const active = controls.indexOf(document.activeElement);
  return {
    controls: controls.map((el, index) => ({
      id: el.id || '',
      index,
      tag: el.tagName,
      type: el.type || '',
      value: el.type === 'file' ? null : el.value,
      checked: ['checkbox', 'radio'].includes(el.type) ? el.checked : null,
      start: typeof el.selectionStart === 'number' ? el.selectionStart : null,
      end: typeof el.selectionEnd === 'number' ? el.selectionEnd : null,
    })),
    active,
  };
}

function restoreFormState(snapshot) {
  if (!snapshot) return;
  const root = $('#main');
  if (!root) return;
  const controls = [...root.querySelectorAll('input, textarea, select')];
  for (const saved of snapshot.controls) {
    const el = saved.id ? controls.find((item) => item.id === saved.id)
      : controls[saved.index]?.tagName === saved.tag && controls[saved.index]?.type === saved.type
        ? controls[saved.index] : null;
    if (!el || el.type === 'file') continue;
    if (saved.checked !== null) el.checked = saved.checked;
    else if (saved.value !== null) el.value = saved.value;
    if (saved.start !== null && saved.end !== null) {
      try { el.setSelectionRange(saved.start, saved.end); } catch { /* Not a text selection control. */ }
    }
  }
  const active = snapshot.active >= 0 ? controls[snapshot.active] : null;
  active?.focus({ preventScroll: true });
}

async function refreshAi() {
  try { aiReady = (await api('GET', '/api/ai/settings')).ready; } catch { /* يبقى غير معروف */ }
  paintNav(parseHash().path);
}
window.addEventListener('ss:ai-changed', refreshAi);

async function logout() {
  try { await api('POST', '/api/auth/logout', {}); } catch { /* حتى لو فشل نُنهي الجلسة محليًا */ }
  session = null; setCsrf(null);
  boot();
}
window.addEventListener('ss:unauth', () => { if (session) { session = null; setCsrf(null); toast('انتهت الجلسة. سجّل الدخول من جديد.', 'warn'); boot(); } });

// ---------------------------------------------------------------- router
async function render() {
  if (!session) return;
  const id = ++renderId;
  cleanups.forEach((f) => { try { f(); } catch { /* تجاهل */ } });
  cleanups = [];
  const { path, query } = parseHash();
  paintNav(path);
  const main = $('#main');
  const m = ROUTES.map((r) => ({ r, hit: path.match(r.re) })).find((x) => x.hit);
  if (!m) {
    main.replaceChildren(h('div', { class: 'card empty' }, h('h1', null, 'الصفحة غير موجودة'), h('a', { class: 'btn primary', href: '#/' }, 'العودة إلى المشاريع')));
    return;
  }
  const params = Object.fromEntries(m.r.keys.map((k, i) => [k, decodeURIComponent(m.hit[i + 1])]));
  main.replaceChildren(loadingBlock());
  const ctx = {
    root: main, params, query, session, path,
    alive: () => id === renderId,
    onCleanup: (f) => cleanups.push(f),
    reload: () => render(),
    navigate,
    setTitle: (title) => { document.title = `${translate(title)} — ${translate('استوديو المواصفات')}`; },
  };
  ctx.setTitle('استوديو المواصفات');
  try {
    const page = await m.r.loader();
    await page(ctx);
  } catch (e) {
    if (id === renderId) main.replaceChildren(errorCard(e, h('a', { class: 'btn', href: '#/' }, 'العودة إلى المشاريع')));
    console.error(e);
  }
  if (id === renderId && lastPath !== path) { main.focus({ preventScroll: true }); window.scrollTo(0, 0); }
  lastPath = path;
}
window.addEventListener('hashchange', render);
window.addEventListener('ss:language-changed', async () => {
  if (!session) return;
  const languageSwitch = $('#language-switch');
  if (languageSwitch) languageSwitch.textContent = getLanguage() === 'ar' ? 'English' : 'العربية';
  const snapshot = captureFormState();
  await render();
  restoreFormState(snapshot);
});

// ---------------------------------------------------------------- boot
async function boot() {
  let status;
  try {
    status = await api('GET', '/api/auth/status');
  } catch (e) {
    app.replaceChildren(h('div', { class: 'splash', role: 'alert' }, h('h1', null, 'تعذّر الوصول إلى الخادم'), h('p', null, e.message),
      h('button', { class: 'btn primary', type: 'button', onClick: () => location.reload() }, 'إعادة المحاولة')));
    return;
  }
  if (!status.authenticated) {
    session = null; setCsrf(null);
    renderAuth(app, status, (s) => { session = s; setCsrf(s.csrf); start(); });
    return;
  }
  session = { user: status.user, csrf: status.csrf };
  setCsrf(status.csrf);
  start();
}

function start() {
  buildShell();
  lastPath = null;
  if (!location.hash) location.hash = '#/';
  refreshAi();
  render();
}

boot();
