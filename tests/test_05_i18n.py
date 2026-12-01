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
    assert "getLanguage() === 'en' ? STAGE[k].en : STAGE[k].ar" in labels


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


def test_stage_names_and_descriptions_follow_the_selected_language():
    labels = (ROOT / "static" / "js" / "labels.js").read_text(encoding="utf-8")
    projects = (ROOT / "static" / "js" / "pages" / "projects.js").read_text(encoding="utf-8")
    project = (ROOT / "static" / "js" / "pages" / "project.js").read_text(encoding="utf-8")
    stage = (ROOT / "static" / "js" / "pages" / "stage.js").read_text(encoding="utf-8")
    qa = (ROOT / "static" / "js" / "pages" / "qa.js").read_text(encoding="utf-8")

    assert "export const stageDescription" in labels
    assert "stageName(s.key)" in projects
    assert "stageDescription(s.key)" in projects
    assert "stageDescription(x.key)" in project
    assert "stageDescription(key)" in stage
    assert "stageName(s.key)" in qa
    assert "s.ar" not in projects
    assert "s.ar" not in qa
    assert "s.blurb" not in projects
    assert "rawText(p.next_step" not in projects


def test_numbers_and_percentages_follow_the_selected_locale():
    dom = (ROOT / "static" / "js" / "dom.js").read_text(encoding="utf-8")
    assert "Number(n).toLocaleString(localeTag()" in dom
    assert "export function fmtPercent" in dom
    assert "localeTag() === 'en-US' ? '%' : '٪'" in dom


def test_dynamic_provider_status_notice_has_an_english_translation():
    i18n = (ROOT / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    ai = (ROOT / "static" / "js" / "pages" / "ai.js").read_text(encoding="utf-8")
    assert r"/^تم اختيار (.+) كمزوّد نشط\.$/" in i18n
    assert "showBtn.textContent = translate(p ? 'إخفاء' : 'إظهار')" in ai


def test_dynamic_arabic_templates_have_translation_rules():
    import re

    i18n = (ROOT / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    rules = i18n.split("const RULES = [", 1)[1].split("\n];", 1)[0]
    rule_patterns = []
    for match in re.finditer(r"\[/((?:\\.|[^/])*)/([gimsuy]*)\s*,", rules):
        try:
            rule_patterns.append(re.compile(match.group(1)))
        except re.error:
            continue

    literal_pattern = re.compile(r"`(?:\\.|[^`\\])*`", re.S)
    arabic = re.compile(r"[\u0600-\u06ff]")

    def replace_expressions(template):
        output = []
        index = 0
        while index < len(template):
            if template.startswith("${", index):
                depth = 1
                index += 2
                while index < len(template) and depth:
                    if template[index] == "{":
                        depth += 1
                    elif template[index] == "}":
                        depth -= 1
                    index += 1
                output.append("DYNAMIC")
            else:
                output.append(template[index])
                index += 1
        return "".join(output)

    modules = [ROOT / "static" / "js" / "main.js", ROOT / "static" / "js" / "dom.js"]
    modules.extend(sorted((ROOT / "static" / "js" / "pages").glob("*.js")))
    missing = []
    for path in modules:
        source = path.read_text(encoding="utf-8")
        for match in literal_pattern.finditer(source):
            template = match.group(0)[1:-1]
            if "${" not in template:
                continue
            sample = replace_expressions(template)
            if not arabic.search(sample):
                continue
            if not any(pattern.search(sample) for pattern in rule_patterns):
                missing.append(f"{path.relative_to(ROOT)}: {template}")
    assert not missing, "Dynamic Arabic UI templates without translation rules:\n" + "\n".join(missing)


def test_language_switch_button_updates_in_shell_and_auth():
    shell = (ROOT / "static" / "js" / "main.js").read_text(encoding="utf-8")
    auth = (ROOT / "static" / "js" / "pages" / "auth.js").read_text(encoding="utf-8")
    assert "id: 'language-switch'" in shell
    assert "languageSwitch.textContent = getLanguage() === 'ar' ? 'English' : 'العربية'" in shell
    assert "rawText(getLanguage() === 'ar' ? 'English' : 'العربية')" in auth
