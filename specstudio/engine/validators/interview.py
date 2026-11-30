"""interview-me rules (upstream SKILL.md) enforced in code."""
from __future__ import annotations

import re

from ...core.util import jaccard
from .common import Report

SOI_FIELDS = ["outcome", "user", "why_now", "success", "constraint", "out_of_scope"]
SOI_LABELS = {"outcome": "Outcome", "user": "User", "why_now": "Why now", "success": "Success",
              "constraint": "Constraint", "out_of_scope": "Out of scope"}
VAGUE = {"scalable", "modern", "robust", "clean", "none", "n/a", "na", "tbd", "لا شيء", "لا يوجد", "-"}
MIN_ANSWERS_FOR_RESTATE = 2
MIN_ANSWERS_FOR_STEP_BACK = 6


def validate_turn(env: dict, ctx: dict) -> Report:
    r = Report()
    st = env.get("stage", {})
    kind = st.get("kind")
    hyp = env.get("hypothesis")
    answered = ctx.get("answered_count", 0)

    if kind not in ("question", "restate", "step_back"):
        r.err("kind_invalid", "stage.kind must be one of question | restate | step_back.")
        return r
    if env.get("documents"):
        r.err("documents_forbidden", "interview-me produces no documents; the platform renders the Statement of Intent from stage.statement_of_intent.")
    if ctx.get("restate_pending_approval") is False and ctx.get("stage_completed"):
        r.err("stage_closed", "The interview stage is already approved.")

    # Step 1: honest hypothesis + confidence on every turn
    if not isinstance(hyp, dict) or not str(hyp.get("text", "")).strip():
        r.err("hypothesis_missing", "HYPOTHESIS (one sentence) is required on every turn.")
        conf = None
    else:
        conf = hyp.get("confidence")
        if not isinstance(conf, int) or isinstance(conf, bool) or not 0 <= conf <= 100:
            r.err("confidence_invalid", "CONFIDENCE must be an integer 0-100.")
            conf = None
        elif conf < 70 and not str(hyp.get("reason", "")).strip():
            r.err("reason_missing", "Confidence below ~70% requires a one-line 'Reason for uncertainty'.")
        if len(str(hyp.get("text", ""))) > 600:
            r.err("hypothesis_long", "HYPOTHESIS must be ONE sentence.")

    qs = env.get("questions", [])
    if kind == "question":
        if len(qs) != 1:
            r.err("one_question", f"Exactly ONE question per message (got {len(qs)}). Batching is a red flag in the skill.")
        for q in qs:
            if not str(q.get("guess", "")).strip():
                r.err("guess_missing", "Every question must carry the agent's GUESS (a question without a hypothesis is surveying).")
            prev = ctx.get("previous_questions", [])
            for p in prev:
                if jaccard(q["text"], p) >= 0.8:
                    r.err("repeated_question", "This question repeats one that was already asked.", similar_to=p[:120])
                    break
        if conf is not None and conf >= 95 and answered >= MIN_ANSWERS_FOR_RESTATE:
            r.warn("should_restate", "Confidence ≥95% — the skill says to stop interviewing and restate.")
        if ctx.get("vague_last_answer") and not any(q.get("probe") for q in qs):
            r.warn("probe_expected", "The last answer looked buzzword/convention-like; the skill expects the 'what would you actually want?' probe.")
    elif kind == "restate":
        if qs:
            r.err("restate_no_questions", "A restate is the terminal turn of the interview: no further questions.")
        if answered < MIN_ANSWERS_FOR_RESTATE:
            r.err("restate_too_early", f"At least {MIN_ANSWERS_FOR_RESTATE} answered questions are required before a restate.")
        if conf is None or conf < 95:
            r.err("confidence_low", "A restate requires the ~95% confidence stop condition (confidence >= 95).")
        if st.get("predict_next_three") is not True:
            r.err("predict_test", "The 95% test: you must be able to predict the user's reaction to the next three questions (stage.predict_next_three=true).")
        soi = st.get("statement_of_intent")
        if not isinstance(soi, dict):
            r.err("soi_missing", "stage.statement_of_intent is required for a restate.")
        else:
            for f in SOI_FIELDS:
                v = str(soi.get(f, "")).strip()
                if not v:
                    r.err("soi_field_missing", f"Statement of Intent field '{SOI_LABELS[f]}' is empty (Out of scope is non-negotiable)." if f == "out_of_scope" else f"Statement of Intent field '{SOI_LABELS[f]}' is empty.", field=f)
                elif v.lower() in VAGUE:
                    r.err("soi_field_vague", f"Field '{SOI_LABELS[f]}' is a placeholder/buzzword, not a concrete statement.", field=f)
                elif "\n" in v or len(v) > 400:
                    r.err("soi_field_long", f"Field '{SOI_LABELS[f]}' must be one tight line.", field=f)
    elif kind == "step_back":
        if answered < MIN_ANSWERS_FOR_STEP_BACK:
            r.err("step_back_early", f"Step-back is allowed only after {MIN_ANSWERS_FOR_STEP_BACK}+ answered questions without convergence.")
        if qs:
            r.err("step_back_no_questions", "Step-back asks the user whether to reframe; it carries no new question record.")
    return r


def render_statement_of_intent(soi: dict) -> str:
    lines = ["# Statement of Intent", "", "Here's what I now think you want:", ""]
    for f in SOI_FIELDS:
        label = SOI_LABELS[f] + ":"
        lines.append(f"- {label:<14}{str(soi.get(f, '')).strip()}")
    lines += ["", "> Status: awaiting the user's explicit approval (a vague 'sounds good' is not approval)."]
    return "\n".join(lines) + "\n"


def parse_statement_of_intent(md: str) -> dict:
    out = {}
    for f in SOI_FIELDS:
        m = re.search(rf"^\s*-\s*{re.escape(SOI_LABELS[f])}:\s*(.+)$", md, re.M | re.I)
        if m:
            out[f] = m.group(1).strip()
    return out


def validate_document(content: str, ctx: dict) -> Report:
    r = Report()
    soi = parse_statement_of_intent(content)
    for f in SOI_FIELDS:
        if not soi.get(f):
            r.err("soi_field_missing", f"'{SOI_LABELS[f]}' line is missing or empty.", field=f)
    return r
