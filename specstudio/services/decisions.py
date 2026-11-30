from __future__ import annotations

from ..core.errors import bad, conflict, not_found
from ..core.util import new_id, now, rows
from ..db.conn import tx
from . import index as ctx_index
from . import state, workflow
from .events import emit


def _row(conn, decision_id, project_id):
    r = conn.execute("SELECT * FROM decisions WHERE id=? AND project_id=?", (decision_id, project_id)).fetchone()
    if not r:
        raise not_found("القرار")
    return r


def propose(conn, project_id: str, stage_id: str, key: str, title: str, description: str, rationale: str,
            source_message_id: str | None, created_by: str = "assistant") -> dict:
    """The agent can only PROPOSE. An approved decision is never changed by a proposal; it gets a new 'proposed' version."""
    assert conn.in_transaction
    latest = conn.execute("SELECT * FROM decisions WHERE project_id=? AND decision_key=? ORDER BY version DESC LIMIT 1", (project_id, key)).fetchone()
    if latest and latest["title"] == title and latest["description"] == description and latest["rationale"] == (rationale or ""):
        return dict(latest)
    ver = (latest["version"] + 1) if latest else 1
    did = new_id()
    conn.execute("INSERT INTO decisions(id,project_id,stage_id,decision_key,title,description,rationale,status,source_message_id,version,supersedes_id,modification_reason,created_by,created_at) "
                 "VALUES (?,?,?,?,?,?,?,'proposed',?,?,?,?,?,?)",
                 (did, project_id, stage_id, key, title[:300], description, rationale or "", source_message_id, ver, latest["id"] if latest else None,
                  "اقتراح جديد من المساعد" if latest else None, created_by, now()))
    ctx_index.upsert(conn, project_id, "decision", "decision", key, ver, title, f"{description}\n{rationale or ''}", stage_id=stage_id, approval_state="none")
    emit(conn, project_id, "DecisionProposed", "decision", did, {"key": key, "version": ver}, actor=created_by)
    return dict(conn.execute("SELECT * FROM decisions WHERE id=?", (did,)).fetchone())


def approve(conn, project_id: str, decision_id: str, user_id: str) -> dict:
    with tx(conn):
        d = _row(conn, decision_id, project_id)
        if d["status"] != "proposed":
            raise conflict("not_proposed", "القرار ليس مقترحًا")
        workflow._promote_decision(conn, d)
        emit(conn, project_id, "DecisionApproved", "decision", decision_id, {"key": d["decision_key"], "version": d["version"]}, actor="user")
        impact = workflow.impact_for_decision(conn, project_id, d["decision_key"])
        state.rebuild(conn, project_id)
    return {"decision_id": decision_id, "impact": impact}


def reject(conn, project_id: str, decision_id: str, user_id: str) -> dict:
    with tx(conn):
        d = _row(conn, decision_id, project_id)
        if d["status"] != "proposed":
            raise conflict("not_proposed", "القرار ليس مقترحًا")
        conn.execute("UPDATE decisions SET status='rejected' WHERE id=?", (decision_id,))
        ctx_index.set_approval(conn, project_id, "decision", d["decision_key"], d["version"], "rejected")
        emit(conn, project_id, "DecisionRejected", "decision", decision_id, {"key": d["decision_key"]}, actor="user")
    return {"decision_id": decision_id, "status": "rejected"}


def modify(conn, project_id: str, decision_key: str, description: str, rationale: str, reason: str, user_id: str) -> dict:
    """Changing an approved decision records a modification: new version, link to the old one, mandatory reason."""
    if not (reason or "").strip():
        raise bad("reason_required", "تعديل قرار معتمد يتطلب ذكر السبب")
    if not (description or "").strip():
        raise bad("description_required", "وصف القرار مطلوب")
    with tx(conn):
        latest = conn.execute("SELECT * FROM decisions WHERE project_id=? AND decision_key=? ORDER BY version DESC LIMIT 1", (project_id, decision_key)).fetchone()
        if not latest:
            raise not_found("القرار")
        did = new_id()
        ver = latest["version"] + 1
        conn.execute("INSERT INTO decisions(id,project_id,stage_id,decision_key,title,description,rationale,status,source_message_id,version,supersedes_id,modification_reason,created_by,created_at) "
                     "VALUES (?,?,?,?,?,?,?,'proposed',NULL,?,?,?,'user',?)",
                     (did, project_id, latest["stage_id"], decision_key, latest["title"], description.strip(), (rationale or "").strip(), ver, latest["id"], reason.strip()[:500], now()))
        ctx_index.upsert(conn, project_id, "decision", "decision", decision_key, ver, latest["title"], description, stage_id=latest["stage_id"])
        new = conn.execute("SELECT * FROM decisions WHERE id=?", (did,)).fetchone()
        workflow._promote_decision(conn, new)
        emit(conn, project_id, "DecisionModified", "decision", did, {"key": decision_key, "from": latest["version"], "to": ver, "reason": reason.strip()[:200]}, actor="user")
        impact = workflow.impact_for_decision(conn, project_id, decision_key)
        state.rebuild(conn, project_id)
    return {"decision_id": did, "version": ver, "impact": impact}


def list_decisions(conn, project_id: str) -> list[dict]:
    return rows(conn.execute("SELECT d.*, s.stage_key FROM decisions d LEFT JOIN stages s ON s.id=d.stage_id WHERE d.project_id=? "
                             "ORDER BY d.decision_key, d.version DESC", (project_id,)))
