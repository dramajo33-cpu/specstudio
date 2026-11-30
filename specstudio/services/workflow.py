"""Workflow Engine: the ONLY component allowed to change stage status. The agent can request review, never transition."""
from __future__ import annotations

import sqlite3

from ..core.errors import ApiError, bad, conflict, not_found
from ..core.util import jdump, jload, new_id, now, rows
from ..engine.validators import spec as spec_v
from . import documents as docs
from . import index as ctx_index
from . import state
from .events import emit
from .store import FileStore

ORDER = docs.STAGE_KEYS


# ------------------------------------------------------------------ helpers
def _stage(conn, project_id, key):
    s = docs.stage_row(conn, project_id, key)
    if not s:
        raise not_found("المرحلة")
    return s


def _active_run(conn, project_id) -> bool:
    return conn.execute("SELECT 1 FROM agent_runs WHERE project_id=? AND status IN ('queued','running')", (project_id,)).fetchone() is not None


def _set_runtime(conn, stage_id: str, patch: dict) -> dict:
    rt = jload(conn.execute("SELECT runtime FROM stages WHERE id=?", (stage_id,)).fetchone()["runtime"], {})
    rt.update(patch)
    conn.execute("UPDATE stages SET runtime=? WHERE id=?", (jdump(rt), stage_id))
    return rt


def _transition(conn, project_id, kind, from_id, to_id, reason="", batch=None):
    conn.execute("INSERT INTO stage_transitions(id,project_id,from_stage_id,to_stage_id,kind,reason,approval_batch_id,created_at) VALUES (?,?,?,?,?,?,?,?)",
                 (new_id(), project_id, from_id, to_id, kind, reason, batch, now()))


# --------------------------------------------------------- completion checks
def completion_blockers(conn, stage) -> list[str]:
    key, rt = stage["stage_key"], jload(stage["runtime"], {})
    pend = conn.execute("SELECT COUNT(*) FROM questions WHERE stage_id=? AND status='pending'", (stage["id"],)).fetchone()[0]
    b: list[str] = []
    if key == "interview":
        if not rt.get("restated"):
            b.append("لم يُعرض بيان النية (Statement of Intent) بعد: المقابلة لم تبلغ شرط التوقف")
        if pend:
            b.append("هناك سؤال معلق لم تُجب عنه")
    elif key == "idea-refine":
        hist = rt.get("phase_history", [])
        for ph in ("understand_expand", "evaluate_converge", "sharpen_ship"):
            if ph not in hist:
                b.append(f"المرحلة الفرعية {ph} لم تُنفَّذ بعد")
        if not rt.get("user_reacted"):
            b.append("لم تتفاعل مع التصورات والاتجاهات بعد (المرحلة تفاعلية وليست توليد وثيقة لمرة واحدة)")
    elif key == "spec":
        if not rt.get("assumptions_shown"):
            b.append("لم تُعرض الافتراضات بعد")
        if rt.get("decomposition") and rt.get("map_status") != "approved":
            b.append("خريطة القدرات (Capability Map) لم تُعتمد بعد")
    elif key == "planning":
        if rt.get("plan_conflict"):
            b.append("هناك تعارض مع خطة سابقة غير مكتملة يلزم قرارك فيه")
    if stage["status"] == "active":
        _, outputs = docs.stage_output_status(conn, stage)
        for output in outputs:
            if output["status"] == "approved":
                if (output["type"] == "capability_map" and rt.get("decomposition")
                        and rt.get("map_status") == "approved" and not rt.get("reopened_at")):
                    continue
                title = docs.TITLES.get(output["type"], output["type"])
                if output.get("module_id"):
                    title += f" ({output['module_id']})"
                b.append(f"{title} هو إصدار معتمد سابقًا؛ أعد فتحه وأنشئ إصدارًا جديدًا، ثم أرسله للمراجعة قبل اعتماد المرحلة.")
    return b


# ----------------------------------------------------------------- approvals
def _record_approval(conn, project_id, stage_id, version, batch, user_id, note):
    conn.execute("INSERT INTO approvals(id,project_id,stage_id,artifact_id,artifact_version_id,artifact_version,approval_batch_id,approved_by,approved_at,approval_status,note) "
                 "VALUES (?,?,?,?,?,?,?,?,?,'approved',?)",
                 (new_id(), project_id, stage_id, version["document_id"], version["id"], version["version_number"], batch, user_id, now(), note[:500]))


def _approve_version(conn, project_id, stage_id, version_id, batch, user_id, note):
    v = docs.get_version(conn, version_id)
    prev = docs.approved_version(conn, v["document_id"])
    if prev and prev["id"] != version_id:
        docs.set_status(conn, prev["id"], "superseded")
    if v["approval_status"] != "approved":
        docs.set_status(conn, version_id, "approved")
    _record_approval(conn, project_id, stage_id, v, batch, user_id, note)
    return docs.get_version(conn, version_id)


def approve_stage(conn, store: FileStore, project_id: str, stage_key: str, user_id: str, explicit: bool, note: str = "") -> dict:
    if explicit is not True:
        raise bad("explicit_required", "الاعتماد يتطلب موافقة صريحة (لا يُعتبر الصمت أو عبارة عامة اعتمادًا)")
    stage = _stage(conn, project_id, stage_key)
    proj = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if stage["status"] != "active" or proj["current_stage_id"] != stage["id"]:
        raise conflict("not_active", "هذه المرحلة ليست المرحلة النشطة")
    if _active_run(conn, project_id):
        raise conflict("run_active", "هناك تشغيل للمهارة قيد التنفيذ؛ انتظر اكتماله قبل الاعتماد")
    out, detail = docs.stage_output_status(conn, stage)
    if out != "review":
        approved_previous = [item for item in detail if item["status"] == "approved"]
        if approved_previous:
            blockers = completion_blockers(conn, stage)
            raise conflict("approved_previous", "تحتوي المرحلة المفتوحة مجددًا على إصدارات معتمدة سابقًا. أنشئ لكل مخرج إصدارًا جديدًا وأرسله للمراجعة قبل الاعتماد.",
                           detail=detail, blockers=blockers)
        raise conflict("outputs_not_ready", "المخرجات المطلوبة غير جاهزة للاعتماد (يجب أن تكون كلها في حالة مراجعة بعد اجتياز التحقق)", detail=detail)
    blockers = completion_blockers(conn, stage)
    if blockers:
        raise conflict("completion_blocked", "شروط اكتمال المرحلة غير متحققة", blockers=blockers)

    batch = new_id()
    approved_versions = []
    for d in detail:
        approved_versions.append(_approve_version(conn, project_id, stage["id"], d["version_id"], batch, user_id, note))
    main = approved_versions[0]
    conn.execute("UPDATE stages SET status='completed', completed_at=?, approved_version_id=? WHERE id=?", (now(), main["id"], stage["id"]))
    conn.execute("UPDATE conversations SET status='closed', updated_at=? WHERE stage_id=?", (now(), stage["id"]))
    conn.execute("UPDATE questions SET status='cancelled', updated_at=? WHERE stage_id=? AND status='pending'", (now(), stage["id"]))
    # proposed decisions of this stage become approved decisions
    for d in conn.execute("SELECT * FROM decisions WHERE project_id=? AND stage_id=? AND status='proposed'", (project_id, stage["id"])).fetchall():
        _promote_decision(conn, d)
    if stage_key == "spec":
        _store_requirements(conn, store, project_id, approved_versions)
    emit(conn, project_id, "StageApproved", "stage", stage["id"], {"stage": stage_key, "batch": batch, "versions": [v["id"] for v in approved_versions]}, actor="user")

    nxt_key = ORDER[ORDER.index(stage_key) + 1] if stage_key != ORDER[-1] else None
    result = {"approval_batch_id": batch, "stage": stage_key, "next_stage": nxt_key, "project_completed": nxt_key is None}
    if nxt_key:
        nxt = _stage(conn, project_id, nxt_key)
        resumed = nxt["started_at"] is not None
        conn.execute("UPDATE stages SET status='active', started_at=COALESCE(started_at, ?) WHERE id=?", (now(), nxt["id"]))
        conn.execute("UPDATE conversations SET status='open', updated_at=? WHERE stage_id=?", (now(), nxt["id"]))
        conn.execute("UPDATE projects SET current_stage_id=?, status='active', updated_at=? WHERE id=?", (nxt["id"], now(), project_id))
        _transition(conn, project_id, "complete", stage["id"], nxt["id"], "approved", batch)
        _transition(conn, project_id, "resume" if resumed else "activate", stage["id"], nxt["id"], "", batch)
        emit(conn, project_id, "StageActivated", "stage", nxt["id"], {"stage": nxt_key, "resumed": resumed}, actor="system")
    else:
        conn.execute("UPDATE projects SET status='completed', updated_at=? WHERE id=?", (now(), project_id))
        _transition(conn, project_id, "project_complete", stage["id"], None, "all stages approved", batch)
        emit(conn, project_id, "ProjectCompleted", "project", project_id, {}, actor="system")
    state.rebuild(conn, project_id)
    result["stale"] = stale_outputs(conn, project_id)
    return result


def _promote_decision(conn, d):
    prev = conn.execute("SELECT * FROM decisions WHERE project_id=? AND decision_key=? AND status='approved' AND id<>?", (d["project_id"], d["decision_key"], d["id"])).fetchall()
    for p in prev:
        conn.execute("UPDATE decisions SET status='superseded' WHERE id=?", (p["id"],))
        ctx_index.set_approval(conn, d["project_id"], "decision", p["decision_key"], p["version"], "superseded")
    conn.execute("UPDATE decisions SET status='approved', approved_at=? WHERE id=?", (now(), d["id"]))
    ctx_index.set_approval(conn, d["project_id"], "decision", d["decision_key"], d["version"], "approved", item_kind="decision")


def _store_requirements(conn, store, project_id, versions):
    spec_v_ = next((v for v in versions if docs.get_document(conn, v["document_id"])["document_type"] == "specification"), None)
    if not spec_v_:
        return
    conn.execute("UPDATE requirements SET status='superseded' WHERE project_id=? AND status<>'superseded' AND source_id<>?", (project_id, spec_v_["id"]))
    for r in spec_v.extract_requirements(docs.read_content(conn, store, spec_v_["id"])):
        conn.execute("INSERT OR IGNORE INTO requirements(id,project_id,requirement_type,req_key,description,priority,status,source_id,version,created_at) "
                     "VALUES (?,?,?,?,?,?,'approved',?,?,?)",
                     (new_id(), project_id, r["requirement_type"], r["req_key"], r["description"], r["priority"], spec_v_["id"], spec_v_["version_number"], now()))
        ctx_index.upsert(conn, project_id, "requirement", "requirement", f"{r['req_key']}", spec_v_["version_number"], r["req_key"], r["description"],
                         approval_state="approved")


def approve_capability_map(conn, store, project_id: str, user_id: str, explicit: bool) -> dict:
    if explicit is not True:
        raise bad("explicit_required", "اعتماد خريطة القدرات يتطلب موافقة صريحة")
    stage = _stage(conn, project_id, "spec")
    if stage["status"] != "active":
        raise conflict("not_active", "مرحلة المواصفات ليست نشطة")
    if _active_run(conn, project_id):
        raise conflict("run_active", "هناك تشغيل قيد التنفيذ")
    d = conn.execute("SELECT * FROM documents WHERE project_id=? AND file_path=?", (project_id, docs.canonical_path("capability_map"))).fetchone()
    if not d or not d["current_version_id"]:
        raise conflict("no_map", "لا توجد خريطة قدرات مقترحة")
    v = docs.get_version(conn, d["current_version_id"])
    if v["approval_status"] != "review":
        raise conflict("map_not_review", "الخريطة ليست في حالة مراجعة")
    mods, _, rep = spec_v.parse_capability_map(docs.read_content(conn, store, v["id"]))
    if not rep.ok:
        raise conflict("map_invalid", "خريطة القدرات لا تجتاز التحقق", validation=rep.to_dict())
    _approve_version(conn, project_id, stage["id"], v["id"], new_id(), user_id, "capability map")
    _set_runtime(conn, stage["id"], {"map_status": "approved", "modules": [{"id": m["id"], "responsibility": m["responsibility"], "depends_on": m["depends_on"]} for m in mods]})
    emit(conn, project_id, "CapabilityMapApproved", "document", d["id"], {"version": v["version_number"], "modules": [m["id"] for m in mods]}, actor="user")
    state.rebuild(conn, project_id)
    return {"approved": True, "modules": mods}


def approve_edited_versions(conn, store, project_id: str, version_ids: list[str], user_id: str, explicit: bool, note: str = "") -> dict:
    """Re-approval of NEW versions of documents whose stage is already completed (edit of an approved output)."""
    if explicit is not True:
        raise bad("explicit_required", "الاعتماد يتطلب موافقة صريحة")
    if not version_ids:
        raise bad("no_versions", "لم تُحدد إصدارات")
    batch = new_id()
    for vid in version_ids:
        v = docs.get_version(conn, vid)
        d = docs.get_document(conn, v["document_id"])
        st = conn.execute("SELECT * FROM stages WHERE id=?", (d["stage_id"],)).fetchone()
        if v["project_id"] != project_id:
            raise not_found("إصدار الوثيقة")
        if st["status"] == "active":
            raise conflict("stage_active", "مرحلة هذه الوثيقة نشطة؛ تُعتمد عبر اعتماد المرحلة")
        if d["current_version_id"] != vid or v["approval_status"] != "review":
            raise conflict("not_review", "الإصدار يجب أن يكون أحدث إصدار وفي حالة مراجعة (اجتاز التحقق)")
        _approve_version(conn, project_id, st["id"], vid, batch, user_id, note or "re-approval after edit")
        if st["approved_version_id"] and docs.get_version(conn, st["approved_version_id"])["document_id"] == v["document_id"]:
            conn.execute("UPDATE stages SET approved_version_id=? WHERE id=?", (vid, st["id"]))
        emit(conn, project_id, "ReApproved", "document", d["id"], {"version": v["version_number"], "batch": batch}, actor="user")
    state.rebuild(conn, project_id)
    return {"approval_batch_id": batch, "stale": stale_outputs(conn, project_id)}


# ------------------------------------------------------------------- reopen
def reopen_stage(conn, project_id: str, stage_key: str, user_id: str, reason: str) -> dict:
    if not reason or len(reason.strip()) < 3:
        raise bad("reason_required", "يلزم ذكر سبب العودة إلى المرحلة")
    stage = _stage(conn, project_id, stage_key)
    if stage["status"] != "completed":
        raise conflict("not_completed", "يمكن إعادة فتح مرحلة مكتملة فقط")
    if _active_run(conn, project_id):
        raise conflict("run_active", "هناك تشغيل قيد التنفيذ")
    proj = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    cur = conn.execute("SELECT * FROM stages WHERE id=?", (proj["current_stage_id"],)).fetchone()
    for s in conn.execute("SELECT * FROM stages WHERE project_id=? AND ordinal>? ORDER BY ordinal", (project_id, stage["ordinal"])).fetchall():
        if s["status"] != "locked":
            conn.execute("UPDATE stages SET status='locked' WHERE id=?", (s["id"],))
            _transition(conn, project_id, "pause", s["id"], None, f"upstream stage {stage_key} reopened")
    conn.execute("UPDATE stages SET status='active', completed_at=NULL WHERE id=?", (stage["id"],))
    conn.execute("UPDATE conversations SET status='open', updated_at=? WHERE stage_id=?", (now(), stage["id"]))
    _set_runtime(conn, stage["id"], {"reopened_at": now(), "reopen_reason": reason.strip()[:500]})
    conn.execute("UPDATE projects SET current_stage_id=?, status='active', updated_at=? WHERE id=?", (stage["id"], now(), project_id))
    _transition(conn, project_id, "reopen", cur["id"] if cur else None, stage["id"], reason.strip()[:500])
    emit(conn, project_id, "StageReopened", "stage", stage["id"], {"stage": stage_key, "reason": reason.strip()[:500]}, actor="user")
    state.rebuild(conn, project_id)
    return {"stage": stage_key, "stale": stale_outputs(conn, project_id)}


# -------------------------------------------------------------------- impact
def _latest_source_version(conn, project_id, source_type, ref):
    if source_type == "document":
        r = docs.approved_version(conn, ref)
        return r["version_number"] if r else None
    if source_type == "answer":
        return conn.execute("SELECT MAX(version) FROM answers WHERE question_id=?", (ref,)).fetchone()[0]
    if source_type == "decision":
        return conn.execute("SELECT MAX(version) FROM decisions WHERE project_id=? AND decision_key=? AND status='approved'", (project_id, ref)).fetchone()[0]
    return None


def _label(conn, project_id, source_type, ref) -> str:
    if source_type == "document":
        r = conn.execute("SELECT title FROM documents WHERE id=?", (ref,)).fetchone()
        return r["title"] if r else ref
    if source_type == "answer":
        r = conn.execute("SELECT question_text FROM questions WHERE id=?", (ref,)).fetchone()
        return ("إجابة: " + r["question_text"][:80]) if r else ref
    r = conn.execute("SELECT title FROM decisions WHERE project_id=? AND decision_key=? ORDER BY version DESC LIMIT 1", (project_id, ref)).fetchone()
    return ("قرار: " + r["title"]) if r else ref


def stale_outputs(conn, project_id: str) -> list[dict]:
    """Outputs generated from a source version that has since been superseded. Derived from provenance; never guessed."""
    out: dict[str, dict] = {}
    q = ("SELECT l.source_type,l.source_ref,l.source_version,v.id AS vid,v.version_number,v.approval_status,d.id AS did,d.file_path,d.title,s.stage_key "
         "FROM provenance_links l JOIN document_versions v ON v.id=l.document_version_id JOIN documents d ON d.id=v.document_id "
         "JOIN stages s ON s.id=d.stage_id WHERE l.project_id=? AND v.approval_status<>'superseded' "
         "AND (v.id=d.current_version_id OR v.approval_status='approved')")
    for r in conn.execute(q, (project_id,)).fetchall():
        latest = _latest_source_version(conn, project_id, r["source_type"], r["source_ref"])
        if latest is not None and latest > r["source_version"]:
            e = out.setdefault(r["vid"], {"version_id": r["vid"], "document_id": r["did"], "path": r["file_path"], "title": r["title"],
                                          "stage_key": r["stage_key"], "version": r["version_number"], "status": r["approval_status"], "reasons": []})
            e["reasons"].append({"source_type": r["source_type"], "source_ref": r["source_ref"], "label": _label(conn, project_id, r["source_type"], r["source_ref"]),
                                 "used_version": r["source_version"], "latest_version": latest})
    return sorted(out.values(), key=lambda e: (ORDER.index(e["stage_key"]), e["path"]))


def _dependents(conn, project_id, source_type, ref) -> list[dict]:
    q = ("SELECT DISTINCT d.id AS did,d.file_path,d.title,s.stage_key,s.ordinal FROM provenance_links l JOIN document_versions v ON v.id=l.document_version_id "
         "JOIN documents d ON d.id=v.document_id JOIN stages s ON s.id=d.stage_id WHERE l.project_id=? AND l.source_type=? AND l.source_ref=? ORDER BY s.ordinal, d.file_path")
    return rows(conn.execute(q, (project_id, source_type, ref)))


def _impact(conn, project_id, deps: list[dict]) -> dict:
    stages = sorted({d["stage_key"] for d in deps}, key=ORDER.index)
    return {"affected_documents": [{"document_id": d["did"], "path": d["file_path"], "title": d["title"], "stage_key": d["stage_key"]} for d in deps],
            "affected_stages": stages, "suggested_review": [f"راجع {d['title']} ({d['file_path']})" for d in deps],
            "auto_rerun": False, "summary": (f"يؤثر على {len(deps)} مخرجات في المراحل: {', '.join(stages)}" if deps else "لا مخرجات لاحقة تعتمد عليه حاليًا")}


def impact_for_document(conn, document_id: str) -> dict:
    d = docs.get_document(conn, document_id)
    deps = [x for x in _dependents(conn, d["project_id"], "document", document_id) if x["did"] != document_id]
    return _impact(conn, d["project_id"], deps)


def impact_for_answer(conn, project_id: str, question_id: str) -> dict:
    return _impact(conn, project_id, _dependents(conn, project_id, "answer", question_id))


def impact_for_decision(conn, project_id: str, key: str) -> dict:
    return _impact(conn, project_id, _dependents(conn, project_id, "decision", key))


def acknowledge_still_valid(conn, store, project_id: str, version_id: str, user_id: str, note: str) -> dict:
    """Owner says a stale output is still valid: a NEW version with refreshed provenance (audit trail), back through review."""
    v = docs.get_version(conn, version_id)
    if v["project_id"] != project_id:
        raise not_found("إصدار الوثيقة")
    stale = {s["version_id"]: s for s in stale_outputs(conn, project_id)}
    if version_id not in stale:
        raise conflict("not_stale", "هذا الإصدار ليس قديمًا")
    d = docs.get_document(conn, v["document_id"])
    prov = []
    for r in stale[version_id]["reasons"]:
        prov.append((r["source_type"], r["source_ref"], r["latest_version"]))
    stale_refs = {(r["source_type"], r["source_ref"]) for r in stale[version_id]["reasons"]}
    for l in conn.execute("SELECT * FROM provenance_links WHERE document_version_id=?", (version_id,)).fetchall():
        if (l["source_type"], l["source_ref"]) not in stale_refs:
            prov.append((l["source_type"], l["source_ref"], l["source_version"]))
    nv = docs.create_version(conn, store, project_id, d["id"], docs.read_content(conn, store, version_id), "user",
                             f"تأكيد صلاحية بعد تغيير المصدر: {note[:200]}", user_id=user_id, provenance=prov)
    emit(conn, project_id, "StaleAcknowledged", "document", d["id"], {"from": v["version_number"], "to": nv["version_number"]}, actor="user")
    state.rebuild(conn, project_id)
    return nv
