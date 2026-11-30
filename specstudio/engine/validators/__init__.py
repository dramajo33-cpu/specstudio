"""Validator registry. Pure functions: (envelope|document, ctx) -> Report."""
from __future__ import annotations

from . import idea, interview, plan, spec
from .common import Report
from .envelope import extract_json, validate_envelope

# document types each stage's agent may output (the platform, not the model, decides the file path)
STAGE_DOC_TYPES = {
    "interview": set(),
    "idea-refine": {"idea_refinement"},
    "spec": {"capability_map", "specification", "module_spec"},
    "planning": {"plan", "todo"},
}
STAGE_TURN_VALIDATORS = {
    "interview": interview.validate_turn,
    "idea-refine": idea.validate_turn,
    "spec": spec.validate_turn,
    "planning": plan.validate_turn,
}


def validate_document(doc_type: str, content: str, ctx: dict | None = None, module_id: str | None = None) -> Report:
    ctx = ctx or {}
    if doc_type == "statement_of_intent":
        return interview.validate_document(content, ctx)
    if doc_type == "idea_refinement":
        return idea.validate_document(content, ctx)
    if doc_type in ("capability_map", "specification", "module_spec"):
        return spec.validate_document(doc_type, content, ctx, module_id)
    if doc_type == "plan":
        return plan.validate_plan(content, ctx)
    if doc_type == "todo":
        return plan.validate_todo(content, ctx.get("plan_content"))
    r = Report()
    r.err("doc_type", f"Unknown document type {doc_type!r}")
    return r


__all__ = ["Report", "extract_json", "validate_envelope", "validate_document", "STAGE_DOC_TYPES", "STAGE_TURN_VALIDATORS"]
