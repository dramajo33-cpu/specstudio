"""Regression checks for the native Arabic/English UI."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_both_languages_are_first_class_and_persistent():
    i18n = (ROOT / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    assert "'المشاريع': 'Projects'" in i18n
    assert "'استوديو المواصفات': 'Spec Studio'" in i18n
    assert "localStorage.getItem(STORAGE_KEY)" in i18n
    assert "localStorage.setItem(STORAGE_KEY, language)" in i18n
    assert "language === 'ar' ? 'rtl' : 'ltr'" in i18n


def test_language_switch_is_available_before_and_after_sign_in():
    shell = (ROOT / "static" / "js" / "main.js").read_text(encoding="utf-8")
    auth = (ROOT / "static" / "js" / "pages" / "auth.js").read_text(encoding="utf-8")
    assert "lang-switch" in shell
    assert "lang-switch" in auth
    assert "ss:language-changed" in shell


def test_stage_labels_have_native_english_names_and_descriptions():
    labels = (ROOT / "static" / "js" / "labels.js").read_text(encoding="utf-8")
    assert "blurb_en" in labels
    assert "getLanguage() === 'en' ? STAGE[k].en : STAGE[k].ar" in labels or "getLanguage() === 'en' ? STAGE[k].en : STAGE[k].ar" in labels.replace("(getLanguage()", "getLanguage()")


def test_user_authored_document_text_is_not_translated():
    dom = (ROOT / "static" / "js" / "dom.js").read_text(encoding="utf-8")
    assert "export const rawText" in dom
    assert "RAW_TEXT" in dom

def test_static_arabic_interface_strings_have_english_catalog_entries():
    import re
    catalog_source = (ROOT / 'static' / 'js' / 'i18n.js').read_text(encoding='utf-8')
    catalog = catalog_source.split('const DICT = {', 1)[1].split('\n};', 1)[0]
    keys = set(re.findall(r"^\s*'((?:\\.|[^'])*)'\s*:", catalog, re.M))
    literal_pattern = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`", re.S)
    arabic = re.compile(r'[\u0600-\u06ff]')
    allowed_fragments = {' — لم يؤكد الخادم الحفظ، أعد المحاولة بأمان.'}
    modules = [ROOT / 'static' / 'js' / 'main.js', ROOT / 'static' / 'js' / 'dom.js', ROOT / 'static' / 'js' / 'labels.js']
    modules.extend(sorted((ROOT / 'static' / 'js' / 'pages').glob('*.js')))
    missing = []
    for path in modules:
        source = path.read_text(encoding='utf-8')
        for match in literal_pattern.finditer(source):
            value = match.group(0)[1:-1]
            if arabic.search(value) and '${' not in value and value not in allowed_fragments and value not in keys:
                missing.append(f'{path.relative_to(ROOT)}: {value}')
    assert not missing, 'Arabic UI strings without English entries:\n' + '\n'.join(missing)
