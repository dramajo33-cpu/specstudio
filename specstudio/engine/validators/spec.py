"""spec-driven-development rules: scope check, assumptions first, capability map gate, 17-section spec."""
from __future__ import annotations

import re

from .common import (KEBAB, TAG_RE, Report, body_is_empty, count_list_items, find_section, has_code_block,
                     has_placeholders, split_sections, top_level_bullets)

SPEC_SECTIONS = ["Objective", "User and Use Cases", "Functional Requirements", "Non-Functional Requirements",
                 "Technical Stack", "Architecture Requirements", "Project Structure", "Data Requirements",
                 "API and Integration Requirements", "Security Requirements", "Testing Strategy", "Commands",
                 "Code Style", "Boundaries", "Success Criteria", "Out of Scope", "Open Questions"]
REQ_SECTIONS = {"Functional Requirements": "functional", "Non-Functional Requirements": "non_functional",
                "Security Requirements": "security", "Data Requirements": "data",
                "API and Integration Requirements": "api", "Architecture Requirements": "architecture"}
MODULE_SECTIONS = ["Objective", "Commands", "Project Structure", "Code Style", "Testing Strategy", "Boundaries", "Success Criteria"]
STEPS = ["assumptions", "capability_map", "specify"]


def parse_capability_map(md: str) -> tuple[list[dict], str | None, Report]:
    r = Report()
    mods: list[dict] = []
    for line in md.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3 or set("".join(cells)) <= set("-: "):
            continue
        if cells[0].lower().replace("`", "") in ("module id", "module"):
            continue
        mid = cells[0].replace("`", "").strip()
        deps = [] if cells[2].strip() in ("—", "-", "", "none", "None") else [d.strip().replace("`", "") for d in re.split(r"[,،]", cells[2]) if d.strip()]
        mods.append({"id": mid, "responsibility": cells[1], "depends_on": deps})
    bo = re.search(r"^\s*Build order:\s*(.+)$", md, re.M | re.I)
    ids = [m["id"] for m in mods]
    if len(mods) < 2:
        r.err("map_few", "A capability map needs at least 2 modules (otherwise skip decomposition).")
    for m in mods:
        if not KEBAB.match(m["id"]):
            r.err("module_id", f"Module id {m['id']!r} must be kebab-case.")
        if not m["responsibility"]:
            r.err("module_resp", f"Module {m['id']} has no responsibility.")
        for d in m["depends_on"]:
            if d not in ids:
                r.err("module_dep", f"Module {m['id']} depends on unknown module {d!r}.")
    if len(set(ids)) != len(ids):
        r.err("module_dup", "Duplicate module ids.")
    # no cycles
    graph = {m["id"]: [d for d in m["depends_on"] if d in ids] for m in mods}
    state: dict[str, int] = {}

    def dfs(n: str) -> bool:
        state[n] = 1
        for d in graph.get(n, []):
            if state.get(d) == 1 or (state.get(d) is None and dfs(d)):
                return True
        state[n] = 2
        return False

    if any(state.get(n) is None and dfs(n) for n in list(graph)):
        r.err("module_cycle", "Module dependencies contain a cycle — if two modules each need the other they are one module.")
    if not bo:
        r.err("build_order", "'Build order:' line is required.")
    return mods, (bo.group(1).strip() if bo else None), r


def validate_turn(env: dict, ctx: dict) -> Report:
    r = Report()
    st = env.get("stage", {})
    step = st.get("step")
    docs = env.get("documents", [])
    if step not in STEPS:
        r.err("step_invalid", f"stage.step must be one of {STEPS}.")
        return r
    assumptions = st.get("assumptions") or []
    if step == "assumptions":
        if not ctx.get("assumptions_shown") and len(assumptions) < 3:
            r.err("assumptions_few", "Surface at least 3 explicit assumptions before writing any spec content ('ASSUMPTIONS I'M MAKING').")
        for i, a in enumerate(assumptions):
            if not isinstance(a, dict) or not str(a.get("text", "")).strip():
                r.err("assumption_invalid", f"assumptions[{i}] needs text.")
        if docs:
            r.err("documents_early", "No documents in the assumptions step: surface assumptions first, then the user reacts.")
        if "decomposition" not in st or not isinstance(st.get("decomposition"), bool):
            r.err("scope_check", "stage.decomposition (true/false) is required: the Phase 0 scope check result.")
        elif st["decomposition"] and len(st.get("modules") or []) < 2:
            r.err("scope_check_modules", "decomposition=true requires stage.modules (>=2) as a preview of the capability map.")
    else:
        if not ctx.get("assumptions_shown"):
            r.err("assumptions_first", "Assumptions must be surfaced (and the user must react) before a map or spec is written.")
        elif not ctx.get("user_reacted_since_assumptions"):
            r.err("no_user_reaction", "Wait for the user to correct/confirm the assumptions before writing the spec.")
    if step == "capability_map":
        if not ctx.get("decomposition"):
            r.err("map_not_needed", "The scope check did not call for decomposition; do not impose a split on a simple project.")
        cm = [d for d in docs if d.get("type") == "capability_map"]
        if len(cm) != 1:
            r.err("map_doc", "Exactly one capability_map document is required in this step.")
        for d in cm:
            r.merge(validate_document("capability_map", d["content"], ctx))
        if [d for d in docs if d.get("type") != "capability_map"]:
            r.err("map_only", "The map is gated: do not write module specs or the full spec before the user approves it.")
    if step == "specify":
        if ctx.get("decomposition") and ctx.get("map_status") != "approved":
            r.err("map_not_approved", "The capability map must be approved by the user before any module spec is written.")
        if not docs:
            r.err("documents_missing", "The specify step must produce documents.")
        for d in docs:
            r.merge(validate_document(d["type"], d["content"], ctx, module_id=d.get("module_id")))
            if d["type"] == "module_spec":
                mid = d.get("module_id")
                if not ctx.get("decomposition"):
                    r.err("module_spec_unneeded", "module_spec documents exist only when a capability map was approved.")
                elif mid not in (ctx.get("module_ids") or []):
                    r.err("module_unknown", f"module_id {mid!r} is not in the approved capability map.")
            if d["type"] == "capability_map":
                r.err("map_again", "The capability map is already settled; use step=capability_map to revise it.")
    if env.get("ready_for_review") and step != "specify":
        r.err("ready_early", "ready_for_review is only valid in the specify step.")
    return r


def validate_document(doc_type: str, content: str, ctx: dict | None = None, module_id: str | None = None) -> Report:
    r = Report()
    ctx = ctx or {}
    if doc_type == "capability_map":
        _, _, rr = parse_capability_map(content)
        return r.merge(rr)
    secs = split_sections(content)
    required = SPEC_SECTIONS if doc_type == "specification" else MODULE_SECTIONS
    if doc_type not in ("specification", "module_spec"):
        r.err("doc_type", f"Unsupported document type {doc_type!r}.")
        return r
    for name in required:
        s = find_section(secs, name)
        if s is None:
            r.err("section_missing", f"Required section '{name}' is missing.", section=name)
        elif body_is_empty(s["body"], 3 if name in ("Out of Scope", "Open Questions") else 8):
            r.err("section_empty", f"Section '{name}' is empty or a template placeholder.", section=name)
    ph = has_placeholders(content)
    if ph:
        r.err("placeholders", "Unreplaced template placeholders remain.", examples=ph[:3])
    cmd = find_section(secs, "Commands")
    if cmd and not has_code_block(cmd["body"]):
        r.err("commands_full", "Commands must be full executable commands (in a code block), not tool names.")
    b = find_section(secs, "Boundaries")
    if b:
        for tier in ("always", "ask first", "never"):
            if not re.search(rf"\b{tier}\b", b["body"], re.I):
                r.err("boundaries_tier", f"Boundaries must include the three tiers (missing: {tier}).")
    sc = find_section(secs, "Success Criteria")
    if sc and count_list_items(sc["body"]) < 2:
        r.err("success_testable", "Success Criteria must list >=2 specific, testable conditions as a list.")
    # No task plan here (stage 4 owns it)
    if re.search(r"^\s*[-*]\s*\[[ xX]\]\s*Task\b", content, re.M) or re.search(r"^#{2,4}\s*Task\s+\d+\s*:", content, re.M):
        r.err("tasks_forbidden", "The specification must not contain an implementation task list; that is stage 4's output.")
    if doc_type == "specification":
        # provenance tags: Fact / Assumption / Suggestion / Decision / Needs confirmation
        tagged = untagged = 0
        for name in REQ_SECTIONS:
            s = find_section(secs, name)
            if not s:
                continue
            for b_ in top_level_bullets(s["body"]):
                if TAG_RE.search(b_):
                    tagged += 1
                else:
                    untagged += 1
        if tagged == 0:
            r.err("provenance_tags", "Requirements must be tagged [Fact] / [Assumption] / [Suggestion] / [Decision] / [Needs confirmation] so assumptions never masquerade as facts.")
        elif untagged and tagged / (tagged + untagged) < 0.8:
            r.warn("provenance_tags_partial", f"{untagged} requirement bullets have no provenance tag.")
        ts = find_section(secs, "Technical Stack")
        if ts and re.search(r"\[Fact\]", ts["body"], re.I):
            r.warn("stack_fact", "Technology choices are rarely 'facts'; prefer [Decision]/[Suggestion]/[Assumption].")
    return r


def extract_requirements(md: str) -> list[dict]:
    secs = split_sections(md)
    out, counters = [], {}
    prefix = {"functional": "FR", "non_functional": "NFR", "security": "SEC", "data": "DAT", "api": "API", "architecture": "ARC"}
    for name, rtype in REQ_SECTIONS.items():
        s = find_section(secs, name)
        if not s:
            continue
        for b in top_level_bullets(s["body"]):
            counters[rtype] = counters.get(rtype, 0) + 1
            pm = re.search(r"\b(P[0-3])\b", b)
            out.append({"requirement_type": rtype, "req_key": f"{prefix[rtype]}-{counters[rtype]}",
                        "description": b[:2000], "priority": pm.group(1) if pm else "P1"})
    return out
