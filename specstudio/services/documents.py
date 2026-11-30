"""Documents and their immutable versions (draft → review → approved → superseded)."""
from __future__ import annotations

import difflib
import sqlite3

from ..core.errors import ApiError, conflict, not_found
from ..core.util import jdump, jload, new_id, now, rows
from ..engine import validators as V
from . import index as ctx_index
from .events import emit
from .store import FileStore

STAGE_KEYS = ["interview", "idea-refine", "spec", "planning"]
STAGE_DIRS = {"interview": "01-interview", "idea-refine": "02-idea-refine", "spec": "03-specification", "planning": "04-planning"}
DOC_STAGE = {"statement_of_intent": "interview", "idea_refinement": "idea-refine", "capability_map": "spec",
             "specification": "spec", "module_spec": "spec", "plan": "planning", "todo": "planning"}
TITLES = {"statement_of_intent": "Statement of Intent", "idea_refinement": "Idea Refinement", "capability_map": "Capability Map",
          "specification": "Specification", "module_spec": "Module Spec", "plan": "Implementation Plan", "todo": "Task List (todo)"}
RANK = {"draft": 1, "review": 2, "approved": 3}


def canonical_path(doc_type: str, module_id: str | None = None) -> str:
    return {
        "statement_of_intent": "01-interview/statement-of-intent.md",
        "idea_refinement": "02-idea-refine/idea-refinement.md",
        "capability_map": "03-specification/spec/capability-map.md",
        "specification": "03-specification/specification.md",
        "module_spec": f"03-specification/spec/SPEC-{module_id}.md",
        "plan": "04-planning/tasks/plan.md",
        "todo": "04-planning/tasks/todo.md",
    }[doc_type]


def stage_row(conn: sqlite3.Connection, project_id: str, stage_key: str):
    return conn.execute("SELECT * FROM stages WHERE project_id=? AND stage_key=?", (project_id, stage_key)).fetchone()


def ensure_document(conn, project_id: str, doc_type: str, module_id: str | None = None) -> dict:
    stage = stage_row(conn, project_id, DOC_STAGE[doc_type])
    path = canonical_path(doc_type, module_id)
    row = conn.execute("SELECT * FROM documents WHERE project_id=? AND file_path=?", (project_id, path)).fetchone()
    if row:
        return dict(row)
    did = new_id()
    title = TITLES[doc_type] + (f": {module_id}" if module_id else "")
    conn.execute("INSERT INTO documents(id,project_id,stage_id,document_type,file_path,title,module_id,created_at) VALUES (?,?,?,?,?,?,?,?)",
                 (did, project_id, stage["id"], doc_type, path, title, module_id, now()))
    return dict(conn.execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone())


def get_document(conn, document_id: str) -> dict:
    row = conn.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
    if not row:
        raise not_found("الوثيقة")
    return dict(row)


def get_version(conn, version_id: str) -> dict:
    row = conn.execute("SELECT * FROM document_versions WHERE id=?", (version_id,)).fetchone()
    if not row:
        raise not_found("إصدار الوثيقة")
    return dict(row)


def approved_version(conn, document_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM document_versions WHERE document_id=? AND approval_status='approved' "
                       "ORDER BY version_number DESC LIMIT 1", (document_id,)).fetchone()
    return dict(row) if row else None


def current_version(conn, document_id: str) -> dict | None:
    d = get_document(conn, document_id)
    return get_version(conn, d["current_version_id"]) if d["current_version_id"] else None


def _index_state(status: str) -> str:
    return {"approved": "approved", "superseded": "superseded"}.get(status, "none")


def create_version(conn, store: FileStore, project_id: str, document_id: str, content: str, created_by: str,
                   change_summary: str = "", user_id: str | None = None, agent_run_id: str | None = None,
                   skill_version_id: str | None = None, source_message_id: str | None = None,
                   validation: dict | None = None, status: str = "draft", provenance: list[tuple] | None = None) -> dict:
    assert conn.in_transaction
    doc = get_document(conn, document_id)
    prev = conn.execute("SELECT * FROM document_versions WHERE document_id=? ORDER BY version_number DESC LIMIT 1", (document_id,)).fetchone()
    number = (prev["version_number"] if prev else 0) + 1
    parent = doc["current_version_id"]
    rel, checksum, size = store.write_version(project_id, document_id, number, content)
    vid = new_id()
    conn.execute(
        "INSERT INTO document_versions(id,document_id,project_id,version_number,parent_version_id,created_at,created_by,created_by_user_id,"
        "change_summary,checksum,size_bytes,storage_path,approval_status,agent_run_id,skill_version_id,source_message_id,validation) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (vid, document_id, project_id, number, parent, now(), created_by, user_id, change_summary[:1000], checksum, size, rel,
         "draft", agent_run_id, skill_version_id, source_message_id, jdump(validation or {})))
    if parent:                                       # an unapproved predecessor is replaced; an approved one stays approved
        p = conn.execute("SELECT approval_status FROM document_versions WHERE id=?", (parent,)).fetchone()
        if p and p["approval_status"] in ("draft", "review"):
            conn.execute("UPDATE document_versions SET approval_status='superseded' WHERE id=?", (parent,))
            ctx_index.set_approval(conn, project_id, "document_version", document_id, prev["version_number"], "superseded")
    conn.execute("UPDATE documents SET current_version_id=? WHERE id=?", (vid, document_id))
    for st, ref, ver in (provenance or []):
        conn.execute("INSERT OR IGNORE INTO provenance_links(id,project_id,document_version_id,source_type,source_ref,source_version,created_at) "
                     "VALUES (?,?,?,?,?,?,?)", (new_id(), project_id, vid, st, str(ref), int(ver), now()))
    if status != "draft":
        set_status(conn, vid, status)
    ctx_index.upsert(conn, project_id, "document", "document_version", document_id, number, doc["title"], content,
                     stage_id=doc["stage_id"], document_id=document_id, approval_state="none")
    emit(conn, project_id, "DocumentVersionCreated", "document", document_id,
         {"version_id": vid, "version": number, "by": created_by, "summary": change_summary[:200], "path": doc["file_path"]},
         actor=created_by)
    return get_version(conn, vid)


def set_status(conn, version_id: str, status: str) -> None:
    v = get_version(conn, version_id)
    try:
        conn.execute("UPDATE document_versions SET approval_status=? WHERE id=?", (status, version_id))
    except sqlite3.IntegrityError as e:
        raise conflict("illegal_status", "انتقال حالة غير مسموح للمخرج") from e
    ctx_index.set_approval(conn, v["project_id"], "document_version", v["document_id"], v["version_number"], _index_state(status))


def read_content(conn, store: FileStore, version_id: str) -> str:
    v = get_version(conn, version_id)
    return store.read(v["storage_path"], v["checksum"])


def list_documents(conn, project_id: str) -> list[dict]:
    out = []
    for d in rows(conn.execute("SELECT * FROM documents WHERE project_id=? ORDER BY file_path", (project_id,))):
        cur = get_version(conn, d["current_version_id"]) if d["current_version_id"] else None
        app = approved_version(conn, d["id"])
        st = conn.execute("SELECT stage_key FROM stages WHERE id=?", (d["stage_id"],)).fetchone()
        out.append({**d, "stage_key": st["stage_key"], "current": cur, "approved": app,
                    "has_unapproved_changes": bool(cur and (not app or cur["version_number"] > app["version_number"]))})
    return out


def list_versions(conn, document_id: str) -> list[dict]:
    return rows(conn.execute("SELECT id,version_number,parent_version_id,created_at,created_by,change_summary,checksum,size_bytes,"
                             "approval_status,agent_run_id,skill_version_id FROM document_versions WHERE document_id=? "
                             "ORDER BY version_number DESC", (document_id,)))


def diff_versions(conn, store: FileStore, a_id: str, b_id: str) -> str:
    a, b = get_version(conn, a_id), get_version(conn, b_id)
    if a["document_id"] != b["document_id"]:
        raise ApiError(400, "diff_mismatch", "الإصداران ينتميان لوثيقتين مختلفتين")
    ta, tb = read_content(conn, store, a_id), read_content(conn, store, b_id)
    return "".join(difflib.unified_diff(ta.splitlines(True), tb.splitlines(True), f"v{a['version_number']}", f"v{b['version_number']}"))


# ----------------------------------------------------------------- stage output
def required_documents(conn, stage) -> list[tuple[str, str | None]]:
    key, rt = stage["stage_key"], jload(stage["runtime"], {})
    if key == "interview":
        return [("statement_of_intent", None)]
    if key == "idea-refine":
        return [("idea_refinement", None)]
    if key == "spec":
        req = [("specification", None)]
        if rt.get("decomposition"):
            req = [("capability_map", None)] + req + [("module_spec", m["id"]) for m in rt.get("modules", [])]
        return req
    return [("plan", None), ("todo", None)]


def stage_output_status(conn, stage) -> tuple[str, list[dict]]:
    """('none'|'draft'|'review'|'approved', per-document detail) from the *current* version of every required document."""
    detail, worst = [], 3
    for dtype, mod in required_documents(conn, stage):
        row = conn.execute("SELECT * FROM documents WHERE project_id=? AND file_path=?", (stage["project_id"], canonical_path(dtype, mod))).fetchone()
        cur = get_version(conn, row["current_version_id"]) if row and row["current_version_id"] else None
        detail.append({"type": dtype, "module_id": mod, "document_id": row["id"] if row else None,
                       "status": cur["approval_status"] if cur else "missing", "version_id": cur["id"] if cur else None})
        worst = min(worst, RANK.get(cur["approval_status"], 0) if cur else 0)
    return {0: "none", 1: "draft", 2: "review", 3: "approved"}[worst], detail


# ------------------------------------------------------------------- user edits
def validation_ctx(conn, store: FileStore, doc: dict) -> dict:
    ctx: dict = {}
    if doc["document_type"] == "todo":
        p = conn.execute("SELECT id,current_version_id FROM documents WHERE project_id=? AND file_path=?",
                         (doc["project_id"], canonical_path("plan"))).fetchone()
        if p and p["current_version_id"]:
            ctx["plan_content"] = read_content(conn, store, p["current_version_id"])
    return ctx


def edit_document(conn, store: FileStore, document_id: str, base_version_id: str, content: str, user_id: str,
                  change_summary: str) -> dict:
    """User edit → always a NEW version (never overwrites). Optimistic concurrency on the base version."""
    from . import workflow  # local import: workflow depends on this module
    if not isinstance(content, str) or not content.strip():
        raise ApiError(400, "empty_content", "محتوى الوثيقة فارغ")
    if len(content) > V.envelope.MAX_DOC_CHARS:
        raise ApiError(413, "too_large", "الوثيقة أكبر من الحد المسموح")
    doc = get_document(conn, document_id)
    if doc["current_version_id"] != base_version_id:
        raise conflict("stale_edit", "تغيّرت الوثيقة منذ فتحها؛ أعد تحميل أحدث إصدار ثم أعد تطبيق تعديلك",
                       current_version_id=doc["current_version_id"])
    cur = get_version(conn, base_version_id)
    if content == read_content(conn, store, base_version_id):
        raise ApiError(400, "no_change", "لا توجد تغييرات للحفظ")
    ver = create_version(conn, store, doc["project_id"], document_id, content, "user", change_summary or "تعديل يدوي", user_id=user_id,
                         provenance=[(r["source_type"], r["source_ref"], r["source_version"]) for r in
                                     conn.execute("SELECT * FROM provenance_links WHERE document_version_id=?", (base_version_id,))])
    impact = workflow.impact_for_document(conn, document_id)
    emit(conn, doc["project_id"], "DocumentEdited", "document", document_id,
         {"from_version": cur["version_number"], "to_version": ver["version_number"], "impact": impact["summary"]}, actor="user")
    return {"version": ver, "impact": impact}


def submit_for_review(conn, store: FileStore, version_id: str) -> dict:
    v = get_version(conn, version_id)
    doc = get_document(conn, v["document_id"])
    if doc["current_version_id"] != version_id:
        raise conflict("not_current", "يمكن إرسال أحدث إصدار فقط للمراجعة")
    if v["approval_status"] != "draft":
        raise conflict("not_draft", "الإصدار ليس مسودة")
    content = read_content(conn, store, version_id)
    rep = V.validate_document(doc["document_type"], content, validation_ctx(conn, store, doc), doc["module_id"])
    conn.execute("UPDATE document_versions SET validation=? WHERE id=?", (jdump(rep.to_dict()), version_id))
    if not rep.ok:
        return {"submitted": False, "validation": rep.to_dict()}
    set_status(conn, version_id, "review")
    emit(conn, doc["project_id"], "DocumentSubmittedForReview", "document", doc["id"], {"version_id": version_id}, actor="user")
    return {"submitted": True, "validation": rep.to_dict()}
