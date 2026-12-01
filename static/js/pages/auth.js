import { api } from '../api.js';
import { h, errMsg, rawText } from '../dom.js';
import { getLanguage, toggleLanguage } from '../i18n.js';

export function renderAuth(app, status, onSession) {
  let mode = status.needs_setup ? 'register' : 'login';
  const canRegister = status.needs_setup || status.registration_open;

  function paint(restore = null) {
    const err = h('p', { class: 'save-state bad', role: 'alert' });
    const user = h('input', { id: 'u', type: 'text', autocomplete: 'username', required: true, dir: 'ltr', maxlength: 64, autocapitalize: 'none', spellcheck: 'false' });
    const pass = h('input', { id: 'p', type: 'password', required: true, autocomplete: mode === 'login' ? 'current-password' : 'new-password', dir: 'ltr', minlength: mode === 'register' ? 10 : null });
    const disp = h('input', { id: 'd', type: 'text', autocomplete: 'name', maxlength: 100 });
    if (restore) { user.value = restore.username; pass.value = restore.password; disp.value = restore.displayName; }
    const btn = h('button', { class: 'btn primary', type: 'submit' }, mode === 'login' ? 'دخول' : (status.needs_setup ? 'إنشاء حساب المالك' : 'إنشاء الحساب'));
    const form = h('form', {
      class: 'stack', novalidate: false,
      onSubmit: async (ev) => {
        ev.preventDefault();
        btn.disabled = true; err.textContent = '';
        try {
          const body = { username: user.value.trim(), password: pass.value };
          if (mode === 'register') body.display_name = disp.value.trim();
          const r = await api('POST', mode === 'login' ? '/api/auth/login' : '/api/auth/register', body);
          pass.value = '';
          onSession({ user: r.user, csrf: r.csrf });
        } catch (e) { err.textContent = errMsg(e); btn.disabled = false; }
      },
    },
      h('div', { class: 'field' }, h('label', { for: 'u' }, 'اسم المستخدم'), user, mode === 'register' ? h('p', { class: 'hint' }, '3–64 حرفًا إنجليزيًا أو أرقامًا أو ‎. _ -') : null),
      mode === 'register' ? h('div', { class: 'field' }, h('label', { for: 'd' }, 'الاسم المعروض (اختياري)'), disp) : null,
      h('div', { class: 'field' }, h('label', { for: 'p' }, 'كلمة المرور'), pass, mode === 'register' ? h('p', { class: 'hint' }, '10 أحرف على الأقل.') : null),
      err, btn);

    app.replaceChildren(h('div', { class: 'auth-wrap' }, h('main', { id: 'main' }, h('div', { class: 'card auth-card' },
      h('div', { class: 'row end' }, h('button', { class: 'btn sm lang-switch', type: 'button', onClick: () => {
        const values = { username: user.value, password: pass.value, displayName: disp.value };
        toggleLanguage();
        paint(values);
      }, 'aria-label': 'تغيير اللغة' }, rawText(getLanguage() === 'ar' ? 'English' : 'العربية'))),
      h('div', { class: 'center' }, h('div', { class: 'splash-mark', 'aria-hidden': 'true' }, 'S'), h('h1', null, 'استوديو المواصفات'),
        h('p', { class: 'muted' }, status.needs_setup ? 'لا يوجد حساب بعد. أنشئ حساب المالك الأول.' : 'سجّل الدخول لمتابعة مشاريعك.')),
      form,
      canRegister && !status.needs_setup ? h('p', { class: 'center small' },
        mode === 'login' ? 'ليس لديك حساب؟ ' : 'لديك حساب؟ ',
        h('a', { href: '#', onClick: (e) => { e.preventDefault(); mode = mode === 'login' ? 'register' : 'login'; paint(); } }, mode === 'login' ? 'إنشاء حساب' : 'تسجيل الدخول')) : null))));
    user.focus();
  }
  paint();
}
