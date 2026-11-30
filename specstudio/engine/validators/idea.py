"""idea-refine rules (3 phases, 5-8 variations, assumptions surfaced, Not Doing list)."""
from __future__ import annotations

import re

from .common import Report, body_is_empty, count_list_items, find_section, has_placeholders, split_sections

PHASES = ["understand_expand", "evaluate_converge", "sharpen_ship"]
LENSES = {"inversion", "constraint_removal", "audience_shift", "combination", "simplification", "10x", "expert_lens"}
DIRECTION_FIELDS = ["name", "summary", "user_value", "feasibility", "differentiation", "bets", "could_kill", "ignoring"]
REQUIRED_SECTIONS = ["Problem Statement", "Recommended Direction", "Target Users", "Value Proposition",
                     "Key Assumptions", "MVP Scope", "Not Doing", "Risks", "Open Questions"]


def validate_turn(env: dict, ctx: dict) -> Report:
    r = Report()
    st = env.get("stage", {})
    phase = st.get("phase")
    hist = ctx.get("phase_history", [])
    qs = env.get("questions", [])
    if phase not in PHASES:
        r.err("phase_invalid", f"stage.phase must be one of {PHASES}.")
        return r
    # Phase order (Red flag: jumping straight to Phase 3 output without Phases 1 and 2)
    if phase == "sharpen_ship" and not ("understand_expand" in hist and "evaluate_converge" in hist):
        r.err("phase_skipped", "Cannot produce the Phase 3 one-pager before Phase 1 and Phase 2 have run with the user.")
    if phase == "evaluate_converge" and "understand_expand" not in hist:
        r.err("phase_skipped", "Phase 2 requires Phase 1 first.")
    if phase == "evaluate_converge" and not ctx.get("user_reacted_since_variations"):
        r.err("no_user_reaction", "Phase 2 starts after the user reacts to Phase 1 (which ideas resonated / pushback).")
    if phase == "sharpen_ship" and not ctx.get("user_reacted_since_directions"):
        r.err("no_user_reaction", "Phase 3 starts after the user reacts to the converged directions.")

    variations = st.get("variations", []) or []
    directions = st.get("directions", []) or []

    if phase == "understand_expand":
        if ctx.get("answered_count", 0) == 0 and not ctx.get("variations_given"):
            # first turn: restate HMW + 3-5 sharpening questions, no variations yet
            if not 3 <= len(qs) <= 5:
                r.err("sharpening_questions", f"Phase 1 opens with 3-5 sharpening questions (got {len(qs)}).")
            if variations:
                r.err("variations_too_early", "Do NOT generate variations until who-it's-for and what-success-looks-like are understood.")
            if not str(st.get("how_might_we", "")).strip():
                r.err("hmw_missing", "stage.how_might_we (the restated 'How Might We' problem statement) is required.")
        else:
            if len(qs) > 5:
                r.err("too_many_questions", "At most 5 sharpening questions.")
            if not variations and not qs:
                r.err("variations_missing", "Phase 1 must produce 5-8 idea variations once the sharpening questions are answered.")
            if variations:
                if not 5 <= len(variations) <= 8:
                    r.err("variations_count", f"Generate 5-8 variations (got {len(variations)}); 20+ shallow ideas is an anti-pattern.")
                lenses = set()
                for i, v in enumerate(variations):
                    if not isinstance(v, dict) or not str(v.get("title", "")).strip() or not str(v.get("story", "")).strip():
                        r.err("variation_invalid", f"variations[{i}] needs title and story ('each variation should have a reason it exists').")
                        continue
                    if v.get("lens") not in LENSES:
                        r.err("lens_invalid", f"variations[{i}].lens must be one of {sorted(LENSES)}.")
                    lenses.add(v.get("lens"))
                if len(lenses) < 4:
                    r.warn("lens_diversity", "Use at least 4 different lenses across the variations.")
    elif phase == "evaluate_converge":
        if not 2 <= len(directions) <= 3:
            r.err("directions_count", f"Cluster into 2-3 distinct directions (got {len(directions)}).")
        for i, d in enumerate(directions):
            if not isinstance(d, dict):
                r.err("direction_invalid", f"directions[{i}] must be an object.")
                continue
            for f in DIRECTION_FIELDS:
                if not str(d.get(f, "")).strip():
                    r.err("direction_field", f"directions[{i}].{f} is empty (stress-test + hidden assumptions are mandatory: user value / feasibility / differentiation / what you're betting / what could kill it / what you ignore).")
    elif phase == "sharpen_ship":
        docs = [d for d in env.get("documents", []) if d.get("type") == "idea_refinement"]
        if not docs:
            r.err("document_missing", "Phase 3 must produce the idea_refinement one-pager.")
        for d in docs:
            r.merge(validate_document(d["content"], ctx))
    if env.get("documents") and phase != "sharpen_ship":
        r.err("documents_early", "The one-pager is produced only in Phase 3.")
    if env.get("ready_for_review") and phase != "sharpen_ship":
        r.err("ready_early", "ready_for_review is only valid in Phase 3.")
    return r


def validate_document(content: str, ctx: dict | None = None) -> Report:
    r = Report()
    secs = split_sections(content)
    for name in REQUIRED_SECTIONS:
        s = find_section(secs, name)
        if s is None:
            r.err("section_missing", f"Required section '{name}' is missing.", section=name)
        elif body_is_empty(s["body"]):
            r.err("section_empty", f"Section '{name}' is empty or still a template placeholder.", section=name)
    ka = find_section(secs, "Key Assumptions")
    if ka and count_list_items(ka["body"]) < 3:
        r.err("assumptions_few", "Key Assumptions must list at least 3 assumptions, each with how to test it.")
    nd = find_section(secs, "Not Doing")
    if nd and count_list_items(nd["body"]) < 2:
        r.err("not_doing_few", "The 'Not Doing' list is the most valuable part: list at least 2 items with reasons.")
    ps = find_section(secs, "Problem Statement")
    if ps and not re.search(r"how might we", ps["body"], re.I):
        r.warn("hmw_framing", "Problem Statement should use the 'How Might We' framing.")
    ph = has_placeholders(content)
    if ph:
        r.err("placeholders", "Unreplaced template placeholders remain.", examples=ph[:3])
    return r
