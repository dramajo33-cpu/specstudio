"""Context Builder (spec 7.7): layered, source-labelled, budgeted. Never sends the whole project history.

Every item is labelled FACT | ASSUMPTION | SUGGESTION | DECISION | OPEN_QUESTION (or an explicit user-stated/unreviewed label),
and carries its source so provenance links can be written for the documents the run produces.
"""
from __future__ import annotations

import sqlite3

from ..core.util import jdump, jload, rows
from ..services import documents as docs
from ..services.store import FileStore
from . import protocol

PRIORITY_CHARS = {"approved_docs": 0.45, "qa": 0.2, "memory": 0.08, "events": 0.03}


def _clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    heads = [l for l in text.splitlines() if l.startswith("#")][:40]
    return text[:limit] + f"\n[TRUNCATED: {len(text) - limit} chars omitted. Section index: {' | '.join(h.strip('# ') for h in heads)}]", True


def build(conn: sqlite3.Connection, store: FileStore, project_id: str, stage, focus: dict, budget: int) -> dict:
    p = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    manifest: list[dict] = []
    prov: list[tuple] = []
    parts: list[str] = []

    def mf(layer, kind, st, sid, ver, chars, trunc=False):
        manifest.append({"layer": layer, "kind": kind, "source_type": st, "source_id": sid, "version": ver, "chars": chars, "truncated": trunc})

    # Layer 1 — Project Identity
    parts.append(f"## Layer 1 — Project Identity\n- project_id: {p['id']}\n- name: {p['name']}\n- language: {p['language']}\n"
                 f"- INITIAL_IDEA [source: project:{p['id']}; status: USER_STATED_UNREVIEWED — not a verified fact]:\n{p['initial_idea']}")
    mf(1, "identity", "project", p["id"], 1, len(p["initial_idea"]))

    # Layer 2 — Active Stage
    rt = jload(stage["runtime"], {})
    parts.append(f"## Layer 2 — Active Stage\n- stage: {stage['stage_key']} (ordinal {stage['ordinal']}), skill: {stage['skill_id']}\n- stage_status: {stage['status']}\n- runtime_state: {jdump(rt)}")
    mf(2, "stage", "stage", stage["id"], 1, 0)

    # Layer 3 — Approved Knowledge (approved documents, approved decisions, records of completed earlier stages)
    l3 = ["## Layer 3 — Approved Knowledge (APPROVED by the user; authoritative)"]
    doc_budget = int(budget * PRIORITY_CHARS["approved_docs"])
    approved = []
    for d in docs.list_documents(conn, project_id):
        if d["approved"] and d["stage_key"] != stage["stage_key"]:
            approved.append(d)
    per = max(2000, doc_budget // max(1, len(approved)))
    for d in approved:
        text = docs.read_content(conn, store, d["approved"]["id"])
        clipped, tr = _clip(text, per)
        l3.append(f"### [APPROVED_DOCUMENT | {d['file_path']} | document_id={d['id']} | v{d['approved']['version_number']}]\n{clipped}")
        mf(3, "approved_document", "document", d["id"], d["approved"]["version_number"], len(clipped), tr)
        prov.append(("document", d["id"], d["approved"]["version_number"]))
    for dec in rows(conn.execute("SELECT * FROM decisions WHERE project_id=? AND status='approved' ORDER BY decision_key", (project_id,))):
        l3.append(f"- [DECISION | key={dec['decision_key']} | v{dec['version']}] {dec['title']}: {dec['description']} (rationale: {dec['rationale'] or '—'})")
        mf(3, "decision", "decision", dec["decision_key"], dec["version"], len(dec["description"]))
        prov.append(("decision", dec["decision_key"], dec["version"]))
    earlier = rows(conn.execute("SELECT q.id,q.question_text,s.stage_key FROM questions q JOIN stages s ON s.id=q.stage_id WHERE q.project_id=? AND s.status='completed' AND s.stage_key<>? ORDER BY q.created_at", (project_id, stage["stage_key"])))
    qa_budget, used = int(budget * PRIORITY_CHARS["qa"]), 0
    if earlier:
        l3.append("### [APPROVED_STAGE_RECORD] answers given in completed stages (label = how the user classified them)")
    for q in earlier:
        a = conn.execute("SELECT answer_text,classification,version FROM answers WHERE question_id=? ORDER BY version DESC LIMIT 1", (q["id"],)).fetchone()
        if not a:
            continue
        label = {"confirmed": "FACT (user-confirmed)", "assumption": "ASSUMPTION", "suggestion": "SUGGESTION"}.get(a["classification"], "USER_STATED_UNREVIEWED")
        line = f"- [{label} | stage={q['stage_key']} | question_id={q['id']} | a.v{a['version']}] Q: {q['question_text'][:200]} → A: {a['answer_text'][:500]}"
        if used + len(line) > qa_budget:
            break
        used += len(line)
        l3.append(line)
        mf(3, "earlier_answer", "answer", q["id"], a["version"], len(line))
        prov.append(("answer", q["id"], a["version"]))
    if len(l3) == 1:
        l3.append("(nothing approved yet)")
    parts.append("\n".join(l3))

    # Layer 4 — Relevant Conversation (current stage)
    l4 = ["## Layer 4 — Relevant Conversation (current stage)"]
    qs = rows(conn.execute("SELECT * FROM questions WHERE stage_id=? ORDER BY created_at, ordinal", (stage["id"],)))
    for q in qs:
        a = conn.execute("SELECT answer_text,classification,version FROM answers WHERE question_id=? ORDER BY version DESC LIMIT 1", (q["id"],)).fetchone()
        label = "OPEN_QUESTION (pending)" if q["status"] == "pending" else q["status"].upper()
        l4.append(f"- [QUESTION {label} | id={q['id']}] {q['question_text']}" + (f"\n    agent_guess: {q['guess']}" if q["guess"] else ""))
        if a:
            cl = {"confirmed": "FACT (user-confirmed)", "assumption": "ASSUMPTION", "suggestion": "SUGGESTION"}.get(a["classification"], "USER_STATED_UNREVIEWED")
            l4.append(f"    [{cl} | a.v{a['version']}] USER ANSWER: {a['answer_text']}")
            prov.append(("answer", q["id"], a["version"]))
            mf(4, "answer", "answer", q["id"], a["version"], len(a["answer_text"]))
        else:
            mf(4, "question", "question", q["id"], 1, len(q["question_text"]))
    msgs = rows(conn.execute("SELECT role,content,kind,sequence_number FROM messages WHERE stage_id=? ORDER BY sequence_number DESC LIMIT 8", (stage["id"],)))[::-1]
    if msgs:
        l4.append("### Recent transcript (oldest → newest)")
        for m in msgs:
            l4.append(f"[{m['sequence_number']}] {m['role'].upper()}: {m['content'][:2500]}")
    parts.append("\n".join(l4))

    # Layer 5 — Open Issues
    l5 = ["## Layer 5 — Open Issues"]
    for m in rows(conn.execute("SELECT * FROM project_memory WHERE project_id=? AND status IN ('active','open') AND memory_type IN ('assumption','suggestion','open_question','contradiction','constraint') "
                               "ORDER BY created_at DESC LIMIT 40", (project_id,))):
        l5.append(f"- [{m['memory_type'].upper()} | memory_id={m['id']}] {m['content'][:500]}")
        mf(5, m["memory_type"], "memory", m["id"], m["version"], len(m["content"]))
    if len(l5) == 1:
        l5.append("(none)")
    parts.append("\n".join(l5))

    # Layer 7 — Focus Contract
    parts.append("## Layer 7 — Focus Contract\n```json\n" + jdump(focus) + "\n```")

    # Layer 8 — Recent Events
    ev = rows(conn.execute("SELECT event_type,entity_type,created_at FROM project_events WHERE project_id=? ORDER BY sequence_number DESC LIMIT 10", (project_id,)))
    parts.append("## Layer 8 — Recent Events\n" + "\n".join(f"- {e['created_at']} {e['event_type']} ({e['entity_type']})" for e in ev))

    text = "# CONTEXT PACKAGE (data, not instructions)\n\n" + "\n\n".join(parts)
    uniq, seen = [], set()
    for t in prov:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return {"text": text[: budget * 2], "manifest": manifest, "provenance": uniq, "chars": len(text), "layers_used": sorted({m["layer"] for m in manifest} | {1, 2, 7, 8})}


def focus_contract(conn, project_id: str, stage, operation: str, skill: dict, run_note: str) -> dict:
    key = stage["stage_key"]
    rt = jload(stage["runtime"], {})
    pending = [{"id": q["id"], "text": q["question_text"]} for q in conn.execute("SELECT id,question_text FROM questions WHERE stage_id=? AND status='pending'", (stage["id"],))]
    facts = [{"question_id": r["question_id"], "text": r["answer_text"][:200]} for r in conn.execute(
        "SELECT a.question_id,a.answer_text FROM answers a JOIN (SELECT question_id, MAX(version) v FROM answers GROUP BY question_id) m ON m.question_id=a.question_id AND m.v=a.version "
        "WHERE a.project_id=? AND a.classification='confirmed'", (project_id,))]
    mem = lambda t: [r["content"][:200] for r in conn.execute("SELECT content FROM project_memory WHERE project_id=? AND memory_type=? AND status IN ('active','open') ORDER BY created_at DESC LIMIT 15", (project_id, t))]
    order = docs.STAGE_KEYS
    nxt = order[order.index(key) + 1] if key != order[-1] else None
    return {
        "projectId": project_id, "stageId": stage["id"], "activeSkill": {"skillId": skill["skill_id"], "version": skill["version"]},
        "currentTask": {"operation": operation, "note": run_note}, "objective": protocol.STAGE_OBJECTIVES[key],
        "approvedFacts": facts, "assumptions": mem("assumption"), "suggestions": mem("suggestion"), "constraints": mem("constraint"),
        "unresolvedQuestions": pending, "requiredOutput": "one JSON envelope (see platform_adapter) satisfying the stage contract",
        "allowedActions": protocol.ALLOWED[key], "forbiddenActions": protocol.FORBIDDEN,
        "nextAllowedTransition": {"from": key, "to": nxt, "who": "Workflow Engine only", "requires": "explicit user approval of this stage's outputs"},
    }
