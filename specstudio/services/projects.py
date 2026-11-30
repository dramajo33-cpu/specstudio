from __future__ import annotations

import sqlite3

from ..config import SCHEMA_VERSION
from ..core.errors import ApiError, bad, not_found
from ..core.util import jdump, jload, new_id, now, rows
from ..db.conn import tx
from . import documents as docs
from . import index as ctx_index
from . import state, workflow
from .events import emit
from .skills_registry import SkillRegistry
from .store import FileStore

STAGES = [(1, "interview", "interview-me"), (2, "idea-refine", "idea-refine"),
          (3, "spec", "spec-driven-development"), (4, "planning", "planning-and-task-breakdown")]
STAGE_TITLES = {"interview": ("Interview Me", "المقابلة"), "idea-refine": ("Idea Refine", "تحسين الفكرة"),
                "spec": ("Spec-Driven Development", "المواصفات الهندسية"), "planning": ("Planning and Task Breakdown", "التخطيط وتفكيك المهام")}


def get_owned(conn: sqlite3.Connection, project_id: str, user_id: str) -> dict:
    """Authorisation gate for every project-scoped read/write/export. Non-owners get a 404 (no existence leak)."""
    r = conn.execute("SELECT * FROM projects WHERE id=? AND owner_id=?", (project_id, user_id)).fetchone()
    if not r:
        raise not_found("المشروع")
    return dict(r)


def create_project(conn, registry: SkillRegistry, store: FileStore, user_id: str, name: str, idea: str) -> dict:
    name, idea = (name or "").strip(), (idea or "").strip()
    if not 1 <= len(name) <= 200:
        raise bad("name_invalid", "اسم المشروع مطلوب (حتى 200 حرف)")
    if not 1 <= len(idea) <= 20000:
        raise bad("idea_invalid", "الفكرة الأولية مطلوبة (حتى 20000 حرف)")
    pack = registry.active
    pid, ts = new_id(), now()
    with tx(conn):
        conn.execute("INSERT INTO projects(id,owner_id,name,initial_idea,current_stage_id,status,language,skill_pack,created_at,updated_at,schema_version) "
                     "VALUES (?,?,?,?,NULL,'active','ar',?,?,?,?)", (pid, user_id, name, idea, pack.version, ts, ts, SCHEMA_VERSION))
        ids = {}
        for ordinal, key, skill_id in STAGES:
            svid = registry.version_id(conn, skill_id, pack)
            if conn.execute("SELECT availability FROM skill_versions WHERE id=?", (svid,)).fetchone()["availability"] != "available":
                raise ApiError(503, "skill_unavailable", f"المهارة {skill_id} فشلت في التحقق من سلامتها")
            sid = new_id()
            ids[key] = sid
            conn.execute("INSERT INTO stages(id,project_id,ordinal,stage_key,skill_id,skill_version_id,status,started_at,runtime) VALUES (?,?,?,?,?,?,?,?,'{}')",
                         (sid, pid, ordinal, key, skill_id, svid, "active" if ordinal == 1 else "locked", ts if ordinal == 1 else None))
            conn.execute("INSERT INTO conversations(id,project_id,stage_id,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                         (new_id(), pid, sid, "open" if ordinal == 1 else "closed", ts, ts))
        conn.execute("UPDATE projects SET current_stage_id=? WHERE id=?", (ids["interview"], pid))
        store.init_project(pid)
        mid = new_id()
        conn.execute("INSERT INTO project_memory(id,project_id,stage_id,memory_type,content,source_type,source_id,confidence,status,version,created_at,updated_at) "
                     "VALUES (?,?,?,'note',?,'project',?,NULL,'active',1,?,?)", (mid, pid, None, idea, pid, ts, ts))
        ctx_index.upsert(conn, pid, "note", "memory", mid, 1, "الفكرة الأولية (كما كتبها المستخدم، غير مراجعة)", idea, approval_state="unreviewed")
        emit(conn, pid, "ProjectCreated", "project", pid, {"name": name, "skill_pack": pack.version}, actor="user")
        for key, sid in ids.items():
            emit(conn, pid, "StageCreated", "stage", sid, {"stage": key}, actor="system")
        conn.execute("INSERT INTO stage_transitions(id,project_id,from_stage_id,to_stage_id,kind,reason,approval_batch_id,created_at) VALUES (?,?,NULL,?,'activate','project created',NULL,?)",
                     (new_id(), pid, ids["interview"], ts))
        emit(conn, pid, "StageActivated", "stage", ids["interview"], {"stage": "interview"}, actor="system")
        state.rebuild(conn, pid)
    return get_summary(conn, pid)


def list_projects(conn, user_id: str) -> list[dict]:
    out = []
    for p in conn.execute("SELECT * FROM projects WHERE owner_id=? ORDER BY updated_at DESC", (user_id,)).fetchall():
        prog, per = state.compute_progress(conn, p["id"])
        cur = conn.execute("SELECT stage_key,status FROM stages WHERE id=?", (p["current_stage_id"],)).fetchone()
        st = state.get(conn, p["id"])
        out.append({"id": p["id"], "name": p["name"], "status": p["status"], "created_at": p["created_at"], "updated_at": p["updated_at"],
                    "current_stage": cur["stage_key"] if cur else None, "stage_status": cur["status"] if cur else None,
                    "progress": prog, "stages": per, "next_step": st["next_step"], "blockers": st["blockers"]})
    return out


def get_summary(conn, project_id: str) -> dict:
    p = dict(conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone())
    prog, per = state.compute_progress(conn, project_id)
    stages = []
    for s in conn.execute("SELECT * FROM stages WHERE project_id=? ORDER BY ordinal", (project_id,)).fetchall():
        out, detail = docs.stage_output_status(conn, s)
        sv = conn.execute("SELECT version, source_commit FROM skill_versions WHERE id=?", (s["skill_version_id"],)).fetchone()
        e = next(x for x in per if x["stage_key"] == s["stage_key"])
        stages.append({"id": s["id"], "ordinal": s["ordinal"], "key": s["stage_key"], "skill_id": s["skill_id"], "title": STAGE_TITLES[s["stage_key"]][0],
                       "title_ar": STAGE_TITLES[s["stage_key"]][1], "status": s["status"], "started_at": s["started_at"], "completed_at": s["completed_at"],
                       "approved_version_id": s["approved_version_id"], "progress": e["percent"], "output_status": out, "outputs": detail,
                       "skill_version": sv["version"], "skill_commit": sv["source_commit"], "runtime": jload(s["runtime"], {}),
                       "completion_blockers": workflow.completion_blockers(conn, s) if s["status"] == "active" else []})
    counts = {k: conn.execute(f"SELECT COUNT(*) FROM {t} WHERE project_id=?", (project_id,)).fetchone()[0]
              for k, t in (("documents", "documents"), ("questions", "questions"), ("answers", "answers"), ("decisions", "decisions"), ("messages", "messages"), ("events", "project_events"))}
    return {"project": p, "progress": prog, "stages": stages, "state": state.get(conn, project_id), "counts": counts,
            "stale": workflow.stale_outputs(conn, project_id)}
