// DOM helpers. Text is created as text nodes only; innerHTML is never used.
import { translate, localeTag } from './i18n.js';


const LOCALIZED_ATTRIBUTES = new Set(['placeholder', 'title', 'aria-label', 'aria-description', 'aria-roledescription', 'alt']);
const RAW_TEXT = Symbol('raw-text');
export const rawText = (value) => ({ [RAW_TEXT]: true, value: String(value ?? '') });

export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  let value;
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (v == null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'dataset') Object.assign(el.dataset, v);
      else if (k === 'value') value = v;
      else if (k.length > 2 && k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
      else if (v === true) el.setAttribute(k, '');
      else el.setAttribute(k, LOCALIZED_ATTRIBUTES.has(k) && typeof v === 'string' ? translate(v) : String(v));
    }
  }
  append(el, kids);
  if (value !== undefined) el.value = value;
  return el;
}

export function append(el, kids) {
  for (const k of kids) {
    if (k == null || k === false || k === true) continue;
    if (Array.isArray(k)) append(el, k);
    else if (k instanceof Node) el.append(k);
    else if (k && k[RAW_TEXT]) el.append(document.createTextNode(k.value));
    else el.append(document.createTextNode(translate(String(k))));
  }
  return el;
}

export const $ = (sel, root = document) => root.querySelector(sel);
export const badge = (text, tone = '') => h('span', { class: `badge ${tone}`.trim() }, text);
export const spinner = (small = false) => h('span', { class: small ? 'spinner sm' : 'spinner', 'aria-hidden': 'true' });
export const loadingBlock = (text = 'جارٍ التحميل…') => h('div', { class: 'empty', role: 'status' }, spinner(), h('p', null, text));

export function fmtDate(iso) {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleString(localeTag(), { dateStyle: 'medium', timeStyle: 'short' });
  } catch { return String(iso); }
}

export function fmtNum(n, digits = 0) {
  try { return Number(n).toLocaleString(localeTag(), { maximumFractionDigits: digits }); } catch { return String(n); }
}

export function fmtPercent(n, digits = 0) {
  return `${fmtNum(n, digits)}${localeTag() === 'en-US' ? '%' : '٪'}`;
}

export function randomId() {
  const a = new Uint8Array(16);
  crypto.getRandomValues(a);
  return Array.from(a, (b) => b.toString(16).padStart(2, '0')).join('');
}

export function toast(msg, tone = '') {
  const box = document.getElementById('toasts');
  if (!box) return;
  const t = h('div', { class: `toast ${tone}`.trim() }, msg);
  box.append(t);
  setTimeout(() => t.remove(), tone === 'bad' ? 9000 : 5000);
}

export function confirmDialog({ title, message, confirmText = 'تأكيد', cancelText = 'إلغاء', danger = false }) {
  return new Promise((resolve) => {
    const dlg = h('dialog', { class: 'dlg', 'aria-labelledby': 'dlg-title' },
      h('form', { method: 'dialog' },
        h('h2', { id: 'dlg-title' }, title),
        typeof message === 'string' ? h('p', null, message) : message,
        h('div', { class: 'row end' },
          h('button', { class: 'btn', value: 'cancel', type: 'submit', autofocus: true }, cancelText),
          h('button', { class: `btn ${danger ? 'danger' : 'primary'}`, value: 'ok', type: 'submit' }, confirmText))));
    dlg.addEventListener('close', () => { resolve(dlg.returnValue === 'ok'); dlg.remove(); });
    document.body.append(dlg);
    dlg.showModal();
  });
}

export function viewDialog(title, content) {
  const dlg = h('dialog', { class: 'dlg', 'aria-labelledby': 'vdlg-title' },
    h('form', { method: 'dialog' },
      h('h2', { id: 'vdlg-title' }, title), content,
      h('div', { class: 'row end' }, h('button', { class: 'btn', type: 'submit', autofocus: true }, 'إغلاق'))));
  dlg.addEventListener('close', () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
}

export function errMsg(e) { return translate((e && e.message) || 'حدث خطأ غير متوقع'); }

export function errorCard(e, extra) {
  return h('div', { class: 'card tone-bad', role: 'alert' },
    h('h2', null, 'تعذّر إتمام العملية'), h('p', null, errMsg(e)), extra || null);
}

// ------------------------------------------------------------------ Markdown (آمن، DOM فقط)
const TAG_AR = { Fact: 'حقيقة', Assumption: 'افتراض', Suggestion: 'اقتراح', Decision: 'قرار', 'Open Question': 'سؤال مفتوح' };
const INLINE_SRC = /(`[^`\n]+`)|(\*\*[^*\n]+?\*\*)|\[(Fact|Assumption|Suggestion|Decision|Open Question)\]|\[([^\]\n]+)\]\(([^)\s]+)\)|(\*[^*\s][^*\n]*?\*)/.source;

function safeLink(label, url) {
  if (/^(https?:\/\/|mailto:)/i.test(url)) return h('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, rawText(label));
  return rawText(`${label} (${url})`);
}

function inline(text) {
  const re = new RegExp(INLINE_SRC, 'g');
  const out = [];
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[1]) out.push(h('code', null, m[1].slice(1, -1)));
    else if (m[2]) out.push(h('strong', null, ...inline(m[2].slice(2, -2))));
    else if (m[3]) out.push(h('span', { class: `tag tag-${m[3].toLowerCase().replace(' ', '-')}`, title: `[${m[3]}]` }, TAG_AR[m[3]]));
    else if (m[4] !== undefined) out.push(safeLink(m[4], m[5]));
    else if (m[6]) out.push(h('em', null, ...inline(m[6].slice(1, -1))));
    last = re.lastIndex;
  }
  if (last < text.length) out.push(rawText(text.slice(last)));
  return out;
}

const LIST_RE = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const FENCE_RE = /^\s*(```|~~~)/;
const HR_RE = /^\s*([-*_])(\s*\1){2,}\s*$/;
const SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const cells = (l) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((s) => s.trim());
const startsBlock = (l, next) => /^\s*#{1,6}\s/.test(l) || FENCE_RE.test(l) || LIST_RE.test(l) || /^\s*>/.test(l) || HR_RE.test(l) || (l.includes('|') && next !== undefined && SEP_RE.test(next));

function renderItems(nodes) {
  const list = h(nodes[0].ordered ? 'ol' : 'ul');
  for (const n of nodes) {
    const task = n.text.match(/^\[( |x|X)\]\s+(.*)$/);
    const li = h('li', { dir: 'auto', class: task ? 'task' : null });
    if (task) append(li, [h('input', { type: 'checkbox', disabled: true, checked: task[1] !== ' ', 'aria-label': task[2].slice(0, 80) }), ' ', ...inline(task[2])]);
    else append(li, inline(n.text));
    if (n.children.length) li.append(renderItems(n.children));
    list.append(li);
  }
  return list;
}

function parseList(lines, i) {
  const items = [];
  while (i < lines.length) {
    const m = lines[i].match(LIST_RE);
    if (m) { items.push({ indent: m[1].replace(/\t/g, '    ').length, ordered: /\d/.test(m[2]), text: m[3], children: [] }); i++; continue; }
    if (items.length && /^\s{2,}\S/.test(lines[i]) && !FENCE_RE.test(lines[i])) { items[items.length - 1].text += ` ${lines[i].trim()}`; i++; continue; }
    break;
  }
  const root = { children: [], indent: -1 };
  const stack = [root];
  for (const it of items) {
    while (stack.length > 1 && stack[stack.length - 1].indent >= it.indent) stack.pop();
    stack[stack.length - 1].children.push(it);
    stack.push(it);
  }
  return [renderItems(root.children), i];
}

export function md(src) {
  const frag = document.createDocumentFragment();
  const lines = String(src ?? '').replace(/\r\n?/g, '\n').split('\n');
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*$/.test(line)) { i++; continue; }
    const fence = line.match(FENCE_RE);
    if (fence) {
      const buf = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith(fence[1])) buf.push(lines[i++]);
      i++;
      frag.append(h('pre', { dir: 'ltr' }, h('code', null, rawText(buf.join('\n')))));
      continue;
    }
    const hd = line.match(/^\s*(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (hd) { frag.append(h(`h${Math.min(hd[1].length + 1, 6)}`, { dir: 'auto' }, ...inline(hd[2]))); i++; continue; }
    if (HR_RE.test(line)) { frag.append(h('hr')); i++; continue; }
    if (/^\s*>/.test(line)) {
      const buf = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ''));
      const bq = h('blockquote', { dir: 'auto' });
      bq.append(md(buf.join('\n')));
      frag.append(bq);
      continue;
    }
    if (line.includes('|') && i + 1 < lines.length && SEP_RE.test(lines[i + 1])) {
      const head = cells(line);
      i += 2;
      const body = [];
      while (i < lines.length && lines[i].includes('|') && !/^\s*$/.test(lines[i])) body.push(cells(lines[i++]));
      frag.append(h('div', { class: 'table-wrap' }, h('table', null,
        h('thead', null, h('tr', null, head.map((c) => h('th', { dir: 'auto' }, ...inline(c))))),
        h('tbody', null, body.map((r) => h('tr', null, r.map((c) => h('td', { dir: 'auto' }, ...inline(c)))))))));
      continue;
    }
    if (LIST_RE.test(line)) { const [el, ni] = parseList(lines, i); frag.append(el); i = ni; continue; }
    const buf = [line.trim()];
    i++;
    while (i < lines.length && !/^\s*$/.test(lines[i]) && !startsBlock(lines[i], lines[i + 1])) buf.push(lines[i++].trim());
    frag.append(h('p', { dir: 'auto' }, ...inline(buf.join(' '))));
  }
  return frag;
}

export const mdBox = (text, cls = '') => { const d = h('div', { class: `md ${cls}`.trim() }); d.append(md(text)); return d; };

// فرق unified diff ملوّن
export function diffView(text) {
  if (!text) return h('p', { class: 'muted' }, 'لا فروق بين الإصدارين.');
  const box = h('div', { class: 'diff', role: 'region', 'aria-label': 'الفروق بين الإصدارين' });
  for (const l of text.split('\n')) {
    const cls = l.startsWith('+++') || l.startsWith('---') || l.startsWith('@@') ? 'hunk' : l.startsWith('+') ? 'add' : l.startsWith('-') ? 'del' : '';
    box.append(h('div', { class: cls }, rawText(l || ' ')));
  }
  return box;
}
