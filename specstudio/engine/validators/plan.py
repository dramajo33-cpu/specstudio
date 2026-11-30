"""planning-and-task-breakdown rules: vertical tasks, acceptance + verification, sizing, DAG, checkpoints."""
from __future__ import annotations

import re

from .common import Report, body_is_empty, count_list_items, find_section, split_sections

PLAN_SECTIONS = ["Overview", "Architecture Decisions", "Dependency Graph", "Task List", "Risks and Mitigations", "Open Questions"]
TASK_HEAD = re.compile(r"^##\s+Task\s+(\d+)\s*:\s*(.+?)\s*$", re.M)
FIELDS = [("Description", r"\*\*Description:\*\*"), ("Acceptance criteria", r"\*\*Acceptance criteria:\*\*"),
          ("Verification", r"\*\*Verification:\*\*"), ("Dependencies", r"\*\*Dependencies:\*\*"),
          ("Files likely touched", r"\*\*Files likely touched:\*\*"), ("Estimated scope", r"\*\*Estimated scope:\*\*")]
SIZE_OK = ("xs", "s", "m", "small", "medium")
MAX_FILES = 6


def parse_plan_tasks(md: str) -> list[dict]:
    heads = list(TASK_HEAD.finditer(md))
    tasks = []
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(md)
        nxt = re.search(r"^#{1,2}\s+(?!Task\s+\d+)", md[h.end():end], re.M)   # next non-task H1/H2 ends the block
        if nxt:
            end = h.end() + nxt.start()
        body = md[h.end():end]
        t = {"id": int(h.group(1)), "title": h.group(2), "body": body, "fields": {}}
        marks = []
        for name, pat in FIELDS:
            m = re.search(pat, body)
            if m:
                marks.append((m.start(), m.end(), name))
        marks.sort()
        for j, (s, e, name) in enumerate(marks):
            t["fields"][name] = body[e:marks[j + 1][0] if j + 1 < len(marks) else len(body)].strip()
        tasks.append(t)
    return tasks


def _deps(txt: str) -> list[int] | None:
    t = txt.strip().strip(".").lower()
    if t in ("none", "-", "—", "لا شيء", "لا يوجد", ""):
        return []
    ids = [int(x) for x in re.findall(r"(?:task\s*)?(\d+)", t)]
    return ids or None


def _merge_checkpoints(secs: list[dict]) -> list[dict]:
    """`## Checkpoint: …` written as an H2 between phases belongs to the Task List that precedes it."""
    out: list[dict] = []
    for s in secs:
        if out and s["norm"].startswith("checkpoint"):
            out[-1]["body"] += f"\n## {s['title']}\n{s['body']}"
        else:
            out.append(s)
    return out


def validate_plan(md: str, ctx: dict | None = None) -> Report:
    r = Report()
    secs = _merge_checkpoints(split_sections(md))
    for name in PLAN_SECTIONS:
        s = find_section(secs, name)
        if s is None:
            r.err("section_missing", f"Required plan section '{name}' is missing.", section=name)
        elif body_is_empty(s["body"]):
            r.err("section_empty", f"Plan section '{name}' is empty or a placeholder.", section=name)
    if not re.search(r"^\s*Source spec:\s*\S+", md, re.M | re.I):
        r.err("source_spec", "'Source spec:' line is required.")
    if not re.search(r"^\s*Codebase inspection:\s*\S+", md, re.M | re.I):
        r.err("codebase_statement", "'Codebase inspection:' line is required — state explicitly that the plan is based on the specification when no repository was inspected (never invent files).")
    if re.search(r"^\s*Tasks tracked in", md, re.M | re.I) is None and re.search(r"external tracker", md, re.I) is None:
        pass
    tasks = parse_plan_tasks(md)
    if not tasks:
        r.err("no_tasks", "No '## Task N: title' sections found.")
        return r
    ids = [t["id"] for t in tasks]
    if ids != list(range(1, len(ids) + 1)):
        r.err("task_ids", f"Task ids must be contiguous 1..N in order (got {ids}).")
    graph: dict[int, list[int]] = {}
    for t in tasks:
        tid, f = t["id"], t["fields"]
        for name, _ in FIELDS:
            if name not in f or not f[name]:
                r.err("task_field", f"Task {tid}: '{name}' is missing.", task=tid, field=name)
        if " and " in t["title"].lower() or " و" in t["title"] and len(t["title"].split()) > 8:
            r.warn("title_and", f"Task {tid}: an 'and' in the title is a sign it is two tasks.", task=tid)
        ac = f.get("Acceptance criteria", "")
        if ac and count_list_items(ac, checkbox=True) < 1:
            r.err("acceptance_items", f"Task {tid}: acceptance criteria must be checklist items.", task=tid)
        elif ac and count_list_items(ac) > 3:
            r.warn("acceptance_many", f"Task {tid}: more than 3 acceptance bullets suggests the task is too large.", task=tid)
        v = f.get("Verification", "")
        if v and count_list_items(v) < 1:
            r.err("verification_items", f"Task {tid}: verification must list concrete checks.", task=tid)
        sz = f.get("Estimated scope", "")
        if sz:
            word = re.split(r"[\s:|(]", sz.strip().lower())[0]
            if word not in SIZE_OK:
                r.err("task_too_large", f"Task {tid}: estimated scope {sz[:30]!r} — L/XL tasks must be broken down further (S/M only).", task=tid)
        files = re.findall(r"`([^`]+)`", f.get("Files likely touched", ""))
        if len(files) > MAX_FILES:
            r.err("task_files", f"Task {tid}: touches {len(files)} files (> ~5); split it.", task=tid)
        elif len(files) == 0 and f.get("Files likely touched"):
            r.warn("task_files_none", f"Task {tid}: list likely files in backticks.", task=tid)
        d = _deps(f.get("Dependencies", ""))
        if d is None:
            r.err("task_deps", f"Task {tid}: Dependencies must be 'None' or task numbers.", task=tid)
            d = []
        graph[tid] = d
    for tid, deps in graph.items():
        for d in deps:
            if d not in graph:
                r.err("dep_unknown", f"Task {tid} depends on non-existent Task {d}.", task=tid)
            elif d >= tid:
                r.err("dep_order", f"Task {tid} depends on Task {d}, which comes later: order tasks so dependencies come first.", task=tid)
    # checkpoints between tasks in the Task List
    tl = find_section(secs, "Task List")
    if tl:
        gap = best = 0
        cps = 0
        for line in tl["body"].splitlines():
            if re.match(r"^\s*[-*]\s*\[[ xX]\]\s*Task\s+\d+", line):
                gap += 1
                best = max(best, gap)
            elif re.match(r"^#{2,4}\s*Checkpoint", line):
                cps += 1
                gap = 0
        if cps == 0:
            r.err("checkpoints", "Add explicit '### Checkpoint: …' entries to the Task List.")
        elif best > 4:
            r.err("checkpoint_gap", f"{best} tasks in a row without a checkpoint; verification checkpoints belong after every 2-3 tasks.")
        elif best > 3:
            r.warn("checkpoint_gap", "More than 3 tasks without a checkpoint.")
        listed = {int(x) for x in re.findall(r"^\s*[-*]\s*\[[ xX]\]\s*Task\s+(\d+)", tl["body"], re.M)}
        if listed and listed != set(ids):
            r.err("task_list_mismatch", "The Task List must index every '## Task N' section exactly once.")
    rk = find_section(secs, "Risks and Mitigations")
    if rk and not re.search(r"^\s*\|.*Risk.*\|.*Mitigation.*\|", rk["body"], re.M | re.I):
        r.err("risk_table", "Risks and Mitigations needs the table (Risk | Impact | Mitigation).")
    return r


def validate_todo(md: str, plan_md: str | None = None) -> Report:
    r = Report()
    items = re.findall(r"^\s*[-*]\s*\[([ xX])\]\s*Task\s+(\d+)\b", md, re.M)
    if not items:
        r.err("todo_empty", "todo.md must be a checklist of '- [ ] Task N: …' items.")
        return r
    ids = [int(i[1]) for i in items]
    if len(set(ids)) != len(ids):
        r.err("todo_dup", "Duplicate task ids in todo.md.")
    if not re.search(r"^#{2,4}\s*Checkpoint", md, re.M):
        r.err("todo_checkpoints", "todo.md must contain checkpoints.")
    if plan_md is not None:
        pids = {t["id"] for t in parse_plan_tasks(plan_md)}
        if pids and set(ids) != pids:
            r.err("todo_plan_mismatch", f"todo.md tasks {sorted(set(ids))} do not match plan.md tasks {sorted(pids)}.")
    return r


def unchecked_count(md: str) -> int:
    return len(re.findall(r"^\s*[-*]\s*\[ \]\s*Task\b", md, re.M))


def validate_turn(env: dict, ctx: dict) -> Report:
    r = Report()
    docs = {d["type"]: d for d in env.get("documents", [])}
    st = env.get("stage", {})
    if not docs:
        if env.get("ready_for_review"):
            r.err("ready_without_docs", "ready_for_review requires plan and todo documents.")
        if len(env.get("questions", [])) > 3:
            r.err("too_many_questions", "At most 3 clarifying questions in planning.")
        return r
    if set(docs) != {"plan", "todo"}:
        r.err("docs_pair", "Planning outputs are exactly two documents: plan (tasks/plan.md) and todo (tasks/todo.md).")
        return r
    if st.get("codebase_inspected") is not False:
        r.err("codebase_flag", "stage.codebase_inspected must be false: this platform has no repository to read; say so instead of inventing files.")
    r.merge(validate_plan(docs["plan"]["content"], ctx))
    r.merge(validate_todo(docs["todo"]["content"], docs["plan"]["content"]))
    return r
