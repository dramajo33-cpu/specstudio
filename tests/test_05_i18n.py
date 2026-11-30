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
