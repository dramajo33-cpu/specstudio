"""Project State (derived, rebuildable) and the honest progress calculation."""
from __future__ import annotations

import sqlite3

from ..core.util import jdump, jload, now, rows
from . import documents as docs

# Milestones are *facts in the database*, never timers or guesses.
#   started  (15): the skill produced its first assistant message
#   engaged  (20): the user answered at least one question / sent a message
#   drafted  (30): every required output has a draft version
#   in review(20): every required output was validated and put in review
#   approved (15 more → 100): the stage's outputs are approved and the stage is completed
MILESTONES = {"started": 15, "engaged": 20, "drafted": 30, "review": 20}


def stage_progress(conn: sqlite3.Connection, stage) -> tuple[float, dict]:
    if stage["status"] == "locked":
        return 0.0, {"state": "locked"}
    if stage["status"] == "completed":
        return 100.0, {"state": "completed"}
    asst = conn.execute("SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id=m.conversation_id "
                        "WHERE c.stage_id=? AND m.role='assistant'", (stage["id"],)).fetchone()[0]
    user = conn.execute("SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id=m.conversation_id "
                        "WHERE c.stage_id=? AND m.role='user'", (stage["id"],)).fetchone()[0]
    out, _ = docs.stage_output_status(conn, stage)
    got = {"started": asst > 0, "engaged": user > 0 and asst > 0, "drafted": out in ("draft", "review", "approved"),
           "review": out in ("review", "approved")}
    return float(sum(MILESTONES[k] for k, ok in got.items() if ok)), {"state": "active", "milestones": got, "output": out}


def compute_progress(conn: sqlite3.Connection, project_id: str) -> tuple[float, list[dict]]:
    per = []
    for s in conn.execute("SELECT * FROM stages WHERE project_id=? ORDER BY ordinal", (project_id,)).fetchall():
        pct, detail = stage_progress(conn, s)
        per.append({"stage_key": s["stage_key"], "ordinal": s["ordinal"], "status": s["status"], "percent": pct, **detail})
    return round(sum(p["percent"] for p in per) / len(per), 1), per


def _next_step(conn, project_id: str, stage, pending: list, blockers: list, out_status: str) -> str:
    if stage is None:
        return "المشروع مكتمل وجاهز للتصدير"
    if blockers:
        return "عالج العوائق المذكورة ثم تابع"
    if pending:
        return "أجب عن السؤال المعلق"
    if out_status == "review":
        return "راجع المخرجات ثم اعتمدها لفتح المرحلة التالية"
    if out_status == "draft":
        return "أرسل المسودة للمراجعة بعد تصحيح أخطاء التحقق"
    return "تابع الحوار مع المهارة الحالية"


def rebuild(conn: sqlite3.Connection, project_id: str) -> dict:
    """Recompute project_state ONLY from persisted rows/events. Safe to call at any time (idempotent)."""
    p = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    stage = conn.execute("SELECT * FROM stages WHERE id=?", (p["current_stage_id"],)).fetchone() if p["current_stage_id"] else None
    last_event = conn.execute("SELECT event_type, sequence_number FROM project_events WHERE project_id=? ORDER BY sequence_number DESC LIMIT 1",
                              (project_id,)).fetchone()
    pending = [r["id"] for r in conn.execute("SELECT id FROM questions WHERE project_id=? AND stage_id=? AND status='pending' ORDER BY created_at, ordinal",
                                             (project_id, stage["id"] if stage else ""))]
    last_q = conn.execute("SELECT id FROM questions WHERE project_id=? ORDER BY created_at DESC, ordinal DESC LIMIT 1", (project_id,)).fetchone()
    last_a = conn.execute("SELECT id FROM answers WHERE project_id=? ORDER BY created_at DESC LIMIT 1", (project_id,)).fetchone()
    last_v = conn.execute("SELECT id FROM document_versions WHERE project_id=? ORDER BY created_at DESC LIMIT 1", (project_id,)).fetchone()
    approved = [{"document_id": r["document_id"], "version_id": r["id"], "version": r["version_number"], "path": r["file_path"]}
                for r in conn.execute("SELECT v.id,v.document_id,v.version_number,d.file_path FROM document_versions v JOIN documents d ON d.id=v.document_id "
                                      "WHERE v.project_id=? AND v.approval_status='approved' ORDER BY d.file_path", (project_id,))]
    missing = [r["content"] for r in conn.execute("SELECT content FROM project_memory WHERE project_id=? AND memory_type='open_question' AND status='open' "
                                                  "ORDER BY created_at DESC LIMIT 20", (project_id,))]
    blockers: list[str] = []
    if stage is not None:
        lr = conn.execute("SELECT status,error_code FROM agent_runs WHERE stage_id=? ORDER BY created_at DESC LIMIT 1", (stage["id"],)).fetchone()
        if lr and lr["status"] in ("failed", "interrupted"):
            blockers.append(f"فشل آخر تشغيل ({lr['error_code'] or lr['status']}) — يمكن إعادة المحاولة")
        rt = jload(stage["runtime"], {})
        if rt.get("plan_conflict"):
            blockers.append("تعارض مع خطة سابقة غير مكتملة — يلزم قرارك")
    from . import workflow
    stale = workflow.stale_outputs(conn, project_id)
    if stale:
        blockers.append(f"{len(stale)} مخرجات لاحقة قد تكون قديمة بعد تغيير في مرحلة سابقة")
    out_status = docs.stage_output_status(conn, stage)[0] if stage else "approved"
    progress, _ = compute_progress(conn, project_id)
    nxt = _next_step(conn, project_id, stage, pending, blockers, out_status)
    seq = last_event["sequence_number"] if last_event else 0
    conn.execute(
        "INSERT INTO project_state(project_id,current_stage_id,stage_status,active_skill,last_operation,last_question_id,pending_question_id,"
        "pending_question_ids,last_answer_id,last_artifact_id,approved_artifacts,missing_info,blockers,next_step,progress,event_sequence,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET current_stage_id=excluded.current_stage_id,"
        "stage_status=excluded.stage_status,active_skill=excluded.active_skill,last_operation=excluded.last_operation,"
        "last_question_id=excluded.last_question_id,pending_question_id=excluded.pending_question_id,pending_question_ids=excluded.pending_question_ids,"
        "last_answer_id=excluded.last_answer_id,last_artifact_id=excluded.last_artifact_id,approved_artifacts=excluded.approved_artifacts,"
        "missing_info=excluded.missing_info,blockers=excluded.blockers,next_step=excluded.next_step,progress=excluded.progress,"
        "event_sequence=excluded.event_sequence,updated_at=excluded.updated_at",
        (project_id, stage["id"] if stage else None, stage["status"] if stage else "completed", stage["skill_id"] if stage else None,
         last_event["event_type"] if last_event else None, last_q["id"] if last_q else None, pending[0] if pending else None, jdump(pending),
         last_a["id"] if last_a else None, last_v["id"] if last_v else None, jdump(approved), jdump(missing), jdump(blockers), nxt, progress, seq, now()))
    return get(conn, project_id)


def get(conn: sqlite3.Connection, project_id: str) -> dict:
    r = dict(conn.execute("SELECT * FROM project_state WHERE project_id=?", (project_id,)).fetchone())
    for k in ("pending_question_ids", "approved_artifacts", "missing_info", "blockers"):
        r[k] = jload(r[k], [])
    return r
