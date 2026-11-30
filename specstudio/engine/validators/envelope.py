"""Parse and structurally validate the model's response envelope (stage-independent)."""
from __future__ import annotations

import json
import re

from .common import FORBIDDEN_KEYS, KEBAB, MEMORY_TYPES, Report

TOP_KEYS = {"message", "analysis", "hypothesis", "questions", "memory", "decisions", "stage", "documents",
            "ready_for_review", "contradictions"}
MAX_DOC_CHARS = 200_000


def extract_json(text: str) -> dict | None:
    """Tolerates ```json fences and leading/trailing prose; never evals anything."""
    if not isinstance(text, str):
        return None
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", t, re.S)
    if m:
        t = m.group(1)
    try:
        v = json.loads(t)
        return v if isinstance(v, dict) else None
    except ValueError:
        pass
    a, b = t.find("{"), t.rfind("}")
    if a != -1 and b > a:
        try:
            v = json.loads(t[a:b + 1])
            return v if isinstance(v, dict) else None
        except ValueError:
            return None
    return None


def validate_envelope(env: dict | None, allowed_doc_types: set[str]) -> tuple[Report, dict, list[str]]:
    """Returns (report, cleaned_envelope, violations). Forbidden/unknown keys are stripped and reported."""
    r = Report()
    violations: list[str] = []
    if not isinstance(env, dict):
        r.err("not_json", "The response must be a single JSON object (the platform protocol).")
        return r, {}, violations
    clean: dict = {}
    for k, v in env.items():
        if k in FORBIDDEN_KEYS:
            violations.append(k)
        elif k in TOP_KEYS:
            clean[k] = v
        else:
            violations.append(k)

    msg = clean.get("message")
    if not isinstance(msg, str) or not msg.strip():
        r.err("message_missing", "`message` (markdown shown to the user) is required.")
    elif len(msg) > 30_000:
        r.err("message_too_long", "`message` is too long.")

    qs = clean.setdefault("questions", [])
    if not isinstance(qs, list):
        r.err("questions_type", "`questions` must be a list.")
        clean["questions"] = qs = []
    for i, q in enumerate(qs):
        if not isinstance(q, dict) or not isinstance(q.get("text"), str) or not q["text"].strip():
            r.err("question_invalid", f"questions[{i}] needs non-empty `text`.")
        elif len(q["text"]) > 2000:
            r.err("question_too_long", f"questions[{i}].text is too long.")

    mem = clean.setdefault("memory", [])
    if not isinstance(mem, list):
        r.err("memory_type", "`memory` must be a list.")
        clean["memory"] = mem = []
    for i, m in enumerate(mem):
        if not isinstance(m, dict) or m.get("type") not in MEMORY_TYPES or not isinstance(m.get("content"), str) or not m["content"].strip():
            r.err("memory_invalid", f"memory[{i}] needs type in {sorted(MEMORY_TYPES)} and non-empty content.")

    decs = clean.setdefault("decisions", [])
    if not isinstance(decs, list):
        r.err("decisions_type", "`decisions` must be a list.")
        clean["decisions"] = decs = []
    for i, d in enumerate(decs):
        if not isinstance(d, dict) or not KEBAB.match(str(d.get("key", ""))) or not str(d.get("title", "")).strip() or not str(d.get("description", "")).strip():
            r.err("decision_invalid", f"decisions[{i}] needs kebab-case `key`, `title` and `description`.")

    docs = clean.setdefault("documents", [])
    if not isinstance(docs, list):
        r.err("documents_type", "`documents` must be a list.")
        clean["documents"] = docs = []
    for i, d in enumerate(docs):
        if not isinstance(d, dict) or not isinstance(d.get("content"), str) or not d["content"].strip():
            r.err("document_invalid", f"documents[{i}] needs a `type` and non-empty markdown `content`.")
            continue
        if d.get("type") not in allowed_doc_types:
            r.err("document_forbidden", f"documents[{i}].type={d.get('type')!r} is not an allowed output of this stage (allowed: {sorted(allowed_doc_types) or 'none'}).")
        if len(d["content"]) > MAX_DOC_CHARS:
            r.err("document_too_large", f"documents[{i}] exceeds {MAX_DOC_CHARS} characters.")

    if "stage" in clean and not isinstance(clean["stage"], dict):
        r.err("stage_type", "`stage` must be an object.")
        clean["stage"] = {}
    clean.setdefault("stage", {})
    clean["ready_for_review"] = bool(clean.get("ready_for_review", False))
    return r, clean, violations
