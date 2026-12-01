"""HTTP API + static hosting (Starlette).

Security model (all enforced here, on the server):
  * session cookie: random token, HttpOnly, SameSite=Strict (+Secure when configured); only its SHA-256 is stored;
  * CSRF: every state-changing request needs the per-session `X-CSRF-Token` + a same-origin `Origin` + a JSON/zip content type;
  * every project-scoped route resolves the project through `projects.get_owned` (non-owners get 404, no existence leak);
  * the AI key is accepted once, validated, encrypted at rest, and is never returned, logged or placed in any export;
  * browser code never talks to the AI provider: all AI traffic goes through AIProviderAdapter on the server;
  * strict CSP (no inline script/style, same-origin only), nosniff, no-store on API responses.
"""
from __future__ import annotations

import json
import mimetypes
import re
import sqlite3
import traceback
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from .ai.edenai import EdenAIProvider
from .ai.anthropic import AnthropicProvider
from .ai.gemini import GeminiProvider
from .ai.openai import OpenAIProvider
from .ai.openai_compatible import OpenAICompatibleProvider
from .ai.provider import AIProvider
from .ai.registry import ProviderRegistry
from .ai.settings import AIProviderAdapter, ProviderSettings
from .config import Settings
from .core.crypto import SecretBox
from .core.errors import ApiError, bad, conflict, not_found
from .core.util import is_uuid, jload, rows
from .db.conn import connect, migrate, tx
from .engine import runner as runner_mod
from .engine.runner import RunService
from .services import auth, decisions as dec_svc, documents as docs, index as ctx_index, portability, projects, qa, skills_registry, state, workflow
from .services.skills_registry import SkillRegistry, read_verified
from .services.store import FileStore

COOKIE = "ss_session"
STAGES = docs.STAGE_KEYS
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
MAX_JSON = 3 * 1024 * 1024


@dataclass
class Container:
    settings: Settings
    connect: Callable[[], sqlite3.Connection]
    registry: SkillRegistry
    store: FileStore
    provider_settings: ProviderSettings
    adapter: AIProviderAdapter
    runs: RunService


@dataclass
class Ctx:
    app: Container
    request: Request
    conn: sqlite3.Connection
    user: dict | None
    session: dict | None
    path: dict
    query: dict
    body: dict = field(default_factory=dict)
    raw: bytes | None = None

    @property
    def uid(self) -> str:
        return self.user["id"]  # type: ignore[index]

    def project(self, pid: str | None = None) -> dict:
        pid = pid or self.path["pid"]
        if not is_uuid(pid):
            raise not_found("المشروع")
        return projects.get_owned(self.conn, pid, self.uid)

    def stage(self, key: str | None = None):
        key = key or self.path["key"]
        if key not in STAGES:
            raise not_found("المرحلة")
        self.project()
        return docs.stage_row(self.conn, self.path["pid"], key)

    def need(self, name: str, typ: type = str, required: bool = True):
        v = self.body.get(name)
        if v is None:
            if required:
                raise bad("field_required", f"الحقل {name} مطلوب")
            return None
        if not isinstance(v, typ):
            raise bad("field_type", f"الحقل {name} من نوع غير صالح")
        return v


def _clean_version(v: dict | None) -> dict | None:
    if not v:
        return None
    return {k: v[k] for k in ("id", "document_id", "version_number", "parent_version_id", "created_at", "created_by", "change_summary", "checksum",
                              "size_bytes", "approval_status", "skill_version_id", "agent_run_id") if k in v}


def _doc_view(conn, store, d: dict, with_content: bool = False) -> dict:
    out = {"id": d["id"], "project_id": d["project_id"], "stage_key": d.get("stage_key"), "document_type": d["document_type"], "file_path": d["file_path"],
           "title": d["title"], "module_id": d["module_id"], "current": _clean_version(d.get("current")), "approved": _clean_version(d.get("approved")),
           "has_unapproved_changes": d.get("has_unapproved_changes")}
    if with_content and d.get("current"):
        out["content"] = docs.read_content(conn, store, d["current"]["id"])
    return out


# ============================================================================ handlers
# ---- auth ------------------------------------------------------------------
def h_status(c: Ctx):
    n = auth.user_count(c.conn)
    base = {"authenticated": bool(c.user), "needs_setup": n == 0, "registration_open": n == 0 or c.app.settings.allow_registration}
    if c.user:
        base |= {"user": c.user, "csrf": c.session["csrf"]}  # type: ignore[index]
    return base


def _login_response(c: Ctx, user: dict, token: str, csrf: str) -> Response:
    resp = JSONResponse({"user": user, "csrf": csrf})
    resp.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=c.app.settings.secure_cookies, path="/", max_age=c.app.settings.session_ttl_hours * 3600)
    return resp


def h_register(c: Ctx):
    u = auth.register(c.conn, c.body.get("username", ""), c.body.get("password", ""), c.body.get("display_name", ""), c.app.settings.allow_registration)
    user, token, csrf = auth.login(c.conn, u["username"], c.body["password"], c.app.settings.session_ttl_hours, c.request.client.host if c.request.client else "")
    return _login_response(c, user, token, csrf)


def h_login(c: Ctx):
    user, token, csrf = auth.login(c.conn, c.body.get("username", ""), c.body.get("password", ""), c.app.settings.session_ttl_hours,
                                   c.request.client.host if c.request.client else "")
    return _login_response(c, user, token, csrf)


def h_logout(c: Ctx):
    auth.logout(c.conn, c.request.cookies.get(COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


# ---- AI settings -------------------------------------------------------------
def h_ai_get(c: Ctx):
    return c.app.provider_settings.view(c.conn, c.uid)


def h_ai_select_provider(c: Ctx):
    return c.app.provider_settings.select_provider(c.conn, c.uid, c.need("provider"))


def h_ai_put_key(c: Ctx):
    return c.app.provider_settings.save_key(
        c.conn, c.uid, c.need("api_key"), c.need("model", str, False), c.need("provider", str, False), c.need("base_url", str, False)
    )


def h_ai_test(c: Ctx):
    return c.app.provider_settings.test_stored(c.conn, c.uid, c.need("provider", str, False))


def h_ai_delete(c: Ctx):
    return c.app.provider_settings.remove_key(c.conn, c.uid, c.need("provider", str, False))


def h_ai_model(c: Ctx):
    return c.app.provider_settings.update_model(
        c.conn, c.uid, c.need("model"), c.need("provider", str, False)
    )


# ---- skills ------------------------------------------------------------------
def h_skills(c: Ctx):
    reg, out = c.app.registry, []
    for pack in reg.packs.values():
        for sid, sk in pack.lock["skills"].items():
            rep = skills_registry.verify_skill(pack, sid)
            out.append({"skill_id": sid, "version": pack.version, "active": pack.version == reg.active_version, "description": sk["description"],
                        "source_repository": pack.lock["sourceRepository"], "source_commit": pack.lock["sourceCommit"], "source_path": sk["sourcePath"],
                        "license": pack.lock["license"], "imported_at": pack.lock["importedAt"], "checksum": sk["checksum"],
                        "dependencies": sk["dependencies"], "integrity_ok": rep["ok"], "problems": rep["problems"],
                        "files": [{k: f[k] for k in ("path", "role", "sha256", "size")} | {"ok": next(x["ok"] for x in rep["files"] if x["path"] == f["path"])} for f in sk["files"]]})
    used = rows(c.conn.execute("SELECT s.stage_key, sv.skill_id, sv.version FROM stages s JOIN skill_versions sv ON sv.id=s.skill_version_id WHERE s.project_id=?", (c.query["project"],))) \
        if c.query.get("project") and is_uuid(c.query["project"]) and c.project(c.query["project"]) else []
    return {"skills": out, "used_by_project": used}


def h_skill_file(c: Ctx):
    reg = c.app.registry
    pack = reg.packs.get(c.query.get("version", reg.active_version))
    sid, rel = c.path["skill_id"], c.query.get("path", "SKILL.md")
    if not pack or sid not in pack.lock["skills"]:
        raise not_found("المهارة")
    try:
        text = read_verified(pack, sid, rel, allow_script=True)
    except skills_registry.SkillIntegrityError as e:
        raise ApiError(404, "skill_file", str(e)) from e
    role = next(f["role"] for f in pack.lock["skills"][sid]["files"] if f["path"] == rel)
    return {"skill_id": sid, "version": pack.version, "path": rel, "role": role, "content": text, "inert": role == "script"}


# ---- projects ----------------------------------------------------------------
def h_projects(c: Ctx):
    return {"projects": projects.list_projects(c.conn, c.uid)}


def h_project_create(c: Ctx):
    return projects.create_project(c.conn, c.app.registry, c.app.store, c.uid, c.body.get("name", ""), c.body.get("initial_idea", ""))


def h_project(c: Ctx):
    c.project()
    s = projects.get_summary(c.conn, c.path["pid"])
    s["runs"] = c.app.runs.list_runs(c.conn, c.path["pid"])[:10]
    return s


def h_state(c: Ctx):
    c.project()
    return state.get(c.conn, c.path["pid"])


def h_state_rebuild(c: Ctx):
    c.project()
    with tx(c.conn):
        return state.rebuild(c.conn, c.path["pid"])


def h_events(c: Ctx):
    c.project()
    after = int(c.query.get("after", 0) or 0)
    limit = min(int(c.query.get("limit", 200) or 200), 500)
    ev = rows(c.conn.execute("SELECT * FROM project_events WHERE project_id=? AND sequence_number>? ORDER BY sequence_number LIMIT ?", (c.path["pid"], after, limit)))
    for e in ev:
        e["payload"] = jload(e["payload"], {})
    return {"events": ev}


def h_context(c: Ctx):
    c.project()
    return {"results": ctx_index.search(c.conn, c.path["pid"], c.query.get("q", ""))}


# ---- stages / conversation ------------------------------------------------------
def h_stage(c: Ctx):
    st = c.stage()
    pid, key = c.path["pid"], c.path["key"]
    out_status, detail = docs.stage_output_status(c.conn, st)
    dlist = [d for d in docs.list_documents(c.conn, pid) if d["stage_key"] == key]
    runs = c.app.runs.list_runs(c.conn, pid, key)
    rt = jload(st["runtime"], {})
    pc = rt.get("plan_conflict")
    return {"stage": {"key": key, "status": st["status"], "skill_id": st["skill_id"], "started_at": st["started_at"], "completed_at": st["completed_at"],
                      "approved_version_id": st["approved_version_id"], "runtime": {k: v for k, v in rt.items() if k != "plan_conflict"}},
            "output_status": out_status, "outputs": detail,
            "blockers": workflow.completion_blockers(c.conn, st) if st["status"] == "active" else [],
            "messages": qa.list_messages(c.conn, pid, key), "questions": qa.list_questions(c.conn, pid, key),
            "documents": [_doc_view(c.conn, c.app.store, d, with_content=True) for d in dlist],
            "decisions": [d for d in dec_svc.list_decisions(c.conn, pid) if d.get("stage_key") == key],
            "runs": runs[:5], "active_run": next((r for r in runs if r["status"] in ("queued", "running")), None),
            "plan_conflict": {"types": pc.get("types"), "message_id": pc.get("message_id")} if pc else None,
            "ai_ready": c.app.provider_settings.is_ready(c.conn, c.uid), "state": state.get(c.conn, pid)}


def h_run_start(c: Ctx):
    c.stage()
    return c.app.runs.enqueue(c.conn, c.path["pid"], c.path["key"], c.uid, retry_of=c.body.get("retry_of") if is_uuid(c.body.get("retry_of")) else None)


def h_run_get(c: Ctx):
    c.project()
    r = c.app.runs.view(c.conn, c.path["rid"]) if is_uuid(c.path["rid"]) else None
    if not r or r["project_id"] != c.path["pid"]:
        raise not_found("التشغيل")
    return r


def _auto_run(c: Ctx, key: str) -> dict:
    try:
        return {"run": c.app.runs.enqueue(c.conn, c.path["pid"], key, c.uid), "run_error": None}
    except ApiError as e:
        return {"run": None, "run_error": e.to_dict()["error"]}


def h_answer(c: Ctx):
    c.project()
    qid = c.path["qid"]
    if not is_uuid(qid):
        raise not_found("السؤال")
    resp = qa.save_answer(c.conn, c.path["pid"], qid, c.body.get("text", ""), c.body.get("classification"), c.body.get("idempotency_key"), c.uid)
    resp = dict(resp)
    resp.update(run=None, run_error=None, auto_run="not_triggered")
    if resp.get("replayed") or (resp.get("answer_version") or 1) > 1:
        return resp
    pend = c.conn.execute("SELECT COUNT(*) FROM questions q JOIN stages s ON s.id=q.stage_id WHERE q.project_id=? AND s.stage_key=? AND q.status='pending'",
                          (c.path["pid"], resp["stage_key"])).fetchone()[0]
    if pend:
        resp["auto_run"] = "pending_questions_remain"
        return resp
    resp["auto_run"] = "triggered"
    return resp | _auto_run(c, resp["stage_key"])


def h_message(c: Ctx):
    c.stage()
    resp = dict(qa.save_message(c.conn, c.path["pid"], c.path["key"], c.body.get("text", ""), c.body.get("idempotency_key"), c.uid))
    resp.update(run=None, run_error=None, auto_run="not_triggered")
    if resp.get("replayed"):
        return resp
    resp["auto_run"] = "triggered"
    return resp | _auto_run(c, c.path["key"])


def h_classify(c: Ctx):
    c.project()
    return qa.set_classification(c.conn, c.path["pid"], c.path["aid"], c.need("classification"), c.uid)


def h_skip(c: Ctx):
    c.project()
    return qa.skip_question(c.conn, c.path["pid"], c.path["qid"], c.uid)


def h_questions(c: Ctx):
    c.project()
    stage = c.query.get("stage")
    if stage and stage not in STAGES:
        raise bad("stage_invalid", "مرحلة غير معروفة")
    return {"questions": qa.list_questions(c.conn, c.path["pid"], stage)}


# ---- approvals / workflow -----------------------------------------------------
def h_approve(c: Ctx):
    c.stage()
    with tx(c.conn):
        return workflow.approve_stage(c.conn, c.app.store, c.path["pid"], c.path["key"], c.uid, c.body.get("explicit") is True, str(c.body.get("note", ""))[:500])


def h_approve_map(c: Ctx):
    c.project()
    with tx(c.conn):
        return workflow.approve_capability_map(c.conn, c.app.store, c.path["pid"], c.uid, c.body.get("explicit") is True)


def h_reopen(c: Ctx):
    c.stage()
    with tx(c.conn):
        return workflow.reopen_stage(c.conn, c.path["pid"], c.path["key"], c.uid, str(c.body.get("reason", "")))


def h_reapprove(c: Ctx):
    c.project()
    ids = c.body.get("version_ids")
    if not isinstance(ids, list) or not all(is_uuid(i) for i in ids):
        raise bad("version_ids", "قائمة الإصدارات غير صالحة")
    with tx(c.conn):
        return workflow.approve_edited_versions(c.conn, c.app.store, c.path["pid"], ids, c.uid, c.body.get("explicit") is True, str(c.body.get("note", ""))[:500])


def h_plan_conflict(c: Ctx):
    c.project()
    return runner_mod.resolve_plan_conflict(c.conn, c.app.store, c.path["pid"], str(c.body.get("decision", "")), c.uid)


def h_ack_stale(c: Ctx):
    c.project()
    if not is_uuid(c.path["vid"]):
        raise not_found("إصدار الوثيقة")
    with tx(c.conn):
        return _clean_version(workflow.acknowledge_still_valid(c.conn, c.app.store, c.path["pid"], c.path["vid"], c.uid, str(c.body.get("note", "")) or "تأكيد المالك"))


# ---- documents ----------------------------------------------------------------
def _doc(c: Ctx) -> dict:
    c.project()
    if not is_uuid(c.path["did"]):
        raise not_found("الوثيقة")
    d = docs.get_document(c.conn, c.path["did"])
    if d["project_id"] != c.path["pid"]:
        raise not_found("الوثيقة")
    return d


def _ver(c: Ctx) -> dict:
    d = _doc(c)
    if not is_uuid(c.path["vid"]):
        raise not_found("إصدار الوثيقة")
    v = docs.get_version(c.conn, c.path["vid"])
    if v["document_id"] != d["id"]:
        raise not_found("إصدار الوثيقة")
    return v


def h_documents(c: Ctx):
    c.project()
    return {"documents": [_doc_view(c.conn, c.app.store, d) for d in docs.list_documents(c.conn, c.path["pid"])]}


def h_document(c: Ctx):
    d = _doc(c)
    full = next(x for x in docs.list_documents(c.conn, c.path["pid"]) if x["id"] == d["id"])
    return {"document": _doc_view(c.conn, c.app.store, full, with_content=True),
            "versions": [_clean_version(v) for v in docs.list_versions(c.conn, d["id"])],
            "impact": workflow.impact_for_document(c.conn, d["id"])}


def h_version(c: Ctx):
    v = _ver(c)
    return {"version": _clean_version(v), "content": docs.read_content(c.conn, c.app.store, v["id"]),
            "provenance": rows(c.conn.execute("SELECT source_type,source_ref,source_version FROM provenance_links WHERE document_version_id=?", (v["id"],)))}


def h_diff(c: Ctx):
    d = _doc(c)
    a, b = c.query.get("a"), c.query.get("b")
    if not (is_uuid(a) and is_uuid(b)):
        raise bad("diff_params", "معرّفا الإصدارين مطلوبان")
    for vid in (a, b):
        if docs.get_version(c.conn, vid)["document_id"] != d["id"]:
            raise not_found("إصدار الوثيقة")
    return {"diff": docs.diff_versions(c.conn, c.app.store, a, b)}


def h_doc_edit(c: Ctx):
    d = _doc(c)
    with tx(c.conn):
        res = docs.edit_document(c.conn, c.app.store, d["id"], str(c.body.get("base_version_id", "")), c.body.get("content"), c.uid, str(c.body.get("change_summary", ""))[:300])
        state.rebuild(c.conn, c.path["pid"])
    return {"version": _clean_version(res["version"]), "impact": res["impact"]}


def h_submit(c: Ctx):
    v = _ver(c)
    with tx(c.conn):
        res = docs.submit_for_review(c.conn, c.app.store, v["id"])
        state.rebuild(c.conn, c.path["pid"])
    return res


# ---- decisions ----------------------------------------------------------------
def h_decisions(c: Ctx):
    c.project()
    return {"decisions": dec_svc.list_decisions(c.conn, c.path["pid"])}


def h_dec_approve(c: Ctx):
    c.project()
    return dec_svc.approve(c.conn, c.path["pid"], c.path["did"], c.uid)


def h_dec_reject(c: Ctx):
    c.project()
    return dec_svc.reject(c.conn, c.path["pid"], c.path["did"], c.uid)


def h_dec_modify(c: Ctx):
    c.project()
    return dec_svc.modify(c.conn, c.path["pid"], c.need("key"), c.need("description"), str(c.body.get("rationale", "")), c.need("reason"), c.uid)


# ---- export / import ----------------------------------------------------------
def h_export(c: Ctx):
    p = c.project()
    blob = portability.export_handoff(c.conn, c.app.store, p["id"])
    return Response(blob, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="specstudio-handoff-{p["id"][:8]}.zip"'})


def h_import(c: Ctx):
    if not c.raw:
        raise bad("empty_upload", "لم يُرسل ملف")
    return portability.import_project(c.conn, c.app.store, c.app.registry, c.app.settings, c.raw, c.uid)


# ============================================================================ routing
def _routes(container: Container) -> list[Route]:
    S = container.settings
    table: list[tuple[str, str, Callable, dict]] = []

    def r(method: str, path: str, fn: Callable, auth_req: bool = True, raw: bool = False):
        table.append((method, path, fn, {"auth": auth_req, "raw": raw}))

    r("GET", "/api/auth/status", h_status, False)
    r("POST", "/api/auth/register", h_register, False)
    r("POST", "/api/auth/login", h_login, False)
    r("POST", "/api/auth/logout", h_logout, False)
    r("GET", "/api/ai/settings", h_ai_get)
    r("PUT", "/api/ai/provider", h_ai_select_provider)
    r("PUT", "/api/ai/key", h_ai_put_key)
    r("POST", "/api/ai/test", h_ai_test)
    r("DELETE", "/api/ai/key", h_ai_delete)
    r("PUT", "/api/ai/model", h_ai_model)
    r("GET", "/api/skills", h_skills)
    r("GET", "/api/skills/{skill_id}/file", h_skill_file)
    r("GET", "/api/projects", h_projects)
    r("POST", "/api/projects", h_project_create)
    r("POST", "/api/projects/import", h_import, raw=True)
    r("GET", "/api/projects/{pid}", h_project)
    r("GET", "/api/projects/{pid}/state", h_state)
    r("POST", "/api/projects/{pid}/state/rebuild", h_state_rebuild)
    r("GET", "/api/projects/{pid}/events", h_events)
    r("GET", "/api/projects/{pid}/context", h_context)
    r("GET", "/api/projects/{pid}/export", h_export)
    r("GET", "/api/projects/{pid}/stages/{key}", h_stage)
    r("POST", "/api/projects/{pid}/stages/{key}/runs", h_run_start)
    r("POST", "/api/projects/{pid}/stages/{key}/messages", h_message)
    r("POST", "/api/projects/{pid}/stages/{key}/approve", h_approve)
    r("POST", "/api/projects/{pid}/stages/{key}/reopen", h_reopen)
    r("GET", "/api/projects/{pid}/runs/{rid}", h_run_get)
    r("POST", "/api/projects/{pid}/questions/{qid}/answers", h_answer)
    r("POST", "/api/projects/{pid}/questions/{qid}/skip", h_skip)
    r("GET", "/api/projects/{pid}/questions", h_questions)
    r("POST", "/api/projects/{pid}/answers/{aid}/classification", h_classify)
    r("POST", "/api/projects/{pid}/capability-map/approve", h_approve_map)
    r("POST", "/api/projects/{pid}/plan-conflict", h_plan_conflict)
    r("POST", "/api/projects/{pid}/approvals/reapprove", h_reapprove)
    r("POST", "/api/projects/{pid}/versions/{vid}/acknowledge", h_ack_stale)
    r("GET", "/api/projects/{pid}/documents", h_documents)
    r("GET", "/api/projects/{pid}/documents/{did}", h_document)
    r("PUT", "/api/projects/{pid}/documents/{did}", h_doc_edit)
    r("GET", "/api/projects/{pid}/documents/{did}/diff", h_diff)
    r("GET", "/api/projects/{pid}/documents/{did}/versions/{vid}", h_version)
    r("POST", "/api/projects/{pid}/documents/{did}/versions/{vid}/submit", h_submit)
    r("GET", "/api/projects/{pid}/decisions", h_decisions)
    r("POST", "/api/projects/{pid}/decisions/{did}/approve", h_dec_approve)
    r("POST", "/api/projects/{pid}/decisions/{did}/reject", h_dec_reject)
    r("POST", "/api/projects/{pid}/decisions/modify", h_dec_modify)

    def same_origin(request: Request) -> bool:
        origin = request.headers.get("origin")
        if origin is None:
            return True                      # non-browser client; browsers always send Origin on cross-site POSTs
        host = request.headers.get("host", "")
        return urlsplit(origin).netloc == host

    def make(fn: Callable, opts: dict):
        async def endpoint(request: Request):
            method = request.method
            try:
                raw, body = None, {}
                if method in ("POST", "PUT", "DELETE", "PATCH"):
                    if not same_origin(request):
                        raise ApiError(403, "bad_origin", "طلب من أصل غير مسموح")
                    limit = S.max_import_bytes if opts["raw"] else MAX_JSON
                    chunks, size = [], 0
                    async for ch in request.stream():
                        size += len(ch)
                        if size > limit:
                            raise ApiError(413, "too_large", "حجم الطلب أكبر من الحد المسموح")
                        chunks.append(ch)
                    data = b"".join(chunks)
                    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
                    if opts["raw"]:
                        if ctype not in ("application/zip", "application/octet-stream", "application/x-zip-compressed"):
                            raise ApiError(415, "content_type", "نوع المحتوى يجب أن يكون application/zip")
                        raw = data
                    elif data:
                        if ctype != "application/json":
                            raise ApiError(415, "content_type", "نوع المحتوى يجب أن يكون application/json")
                        try:
                            body = json.loads(data)
                        except ValueError as e:
                            raise bad("json_invalid", "JSON غير صالح") from e
                        if not isinstance(body, dict):
                            raise bad("json_object", "يجب أن يكون الجسم كائن JSON")
                return await run_in_threadpool(_invoke, container, fn, opts, request, body, raw)
            except ApiError as e:
                return JSONResponse(e.to_dict(), status_code=e.status)
        return endpoint

    return [Route(path, make(fn, opts), methods=[method]) for method, path, fn, opts in table]


def _invoke(container: Container, fn: Callable, opts: dict, request: Request, body: dict, raw: bytes | None):
    conn = container.connect()
    try:
        user = session = None
        resolved = auth.resolve(conn, request.cookies.get(COOKIE))
        if resolved:
            user, session = resolved
        if opts["auth"] and not user:
            raise ApiError(401, "unauthenticated", "يلزم تسجيل الدخول")
        if request.method in ("POST", "PUT", "DELETE", "PATCH") and opts["auth"]:
            if request.headers.get("x-csrf-token") != session["csrf"]:  # type: ignore[index]
                raise ApiError(403, "csrf", "رمز الحماية (CSRF) غير صالح")
        ctx = Ctx(container, request, conn, user, session, dict(request.path_params), dict(request.query_params), body, raw)
        try:
            out = fn(ctx)
        except ApiError:
            raise
        except sqlite3.IntegrityError as e:
            traceback.print_exc()
            raise ApiError(409, "integrity", "تعارض في سلامة البيانات") from e
        except portability.ImportRejected:
            raise
        except (KeyError, ValueError, TypeError) as e:
            traceback.print_exc()
            raise ApiError(400, "bad_request", "طلب غير صالح") from e
        return out if isinstance(out, Response) else JSONResponse(out)
    except ApiError:
        raise
    except Exception:  # noqa: BLE001 — never leak internals; the traceback stays in the server log (which never contains secrets)
        traceback.print_exc()
        raise ApiError(500, "internal_error", "حدث خطأ داخلي في الخادم") from None
    finally:
        conn.close()


# ============================================================================ static + app
def _static_route(static_dir: Path) -> Route:
    root = static_dir.resolve()
    index = root / "index.html"

    async def serve(request: Request):
        rel = request.path_params.get("path", "") or "index.html"
        p = (root / rel).resolve()
        if root not in p.parents or not p.is_file():
            p = index
        if not p.is_file():
            return Response("الواجهة غير مثبّتة", status_code=404)
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        return FileResponse(p, media_type=ctype, headers={"Cache-Control": "no-cache"})
    return Route("/{path:path}", serve, methods=["GET"])


class SecurityHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        is_api = scope["path"].startswith("/api/")

        async def send2(msg):
            if msg["type"] == "http.response.start":
                h = list(msg.get("headers", []))
                extra = {b"content-security-policy": CSP.encode(), b"x-content-type-options": b"nosniff", b"referrer-policy": b"no-referrer",
                         b"x-frame-options": b"DENY", b"cross-origin-opener-policy": b"same-origin"}
                if is_api:
                    extra[b"cache-control"] = b"no-store"
                names = {k.lower() for k, _ in h}
                h += [(k, v) for k, v in extra.items() if k not in names]
                msg["headers"] = h
            await send(msg)
        await self.app(scope, receive, send2)


def create_app(
    settings: Settings | None = None,
    provider: AIProvider | None = None,
    providers: list[AIProvider] | None = None,
) -> Starlette:
    S = settings or Settings.from_env()
    if provider is not None and providers is not None:
        raise ValueError("Pass either 'provider' or 'providers', not both.")
    S.data_dir.mkdir(parents=True, exist_ok=True)
    conn0 = connect(S.db_path)
    migrate(conn0)
    registry = SkillRegistry(S.vendor_dir, S.skill_pack)
    with tx(conn0):
        registry.sync(conn0)
    store = FileStore(S.files_dir)
    box = SecretBox.load(S.master_key_b64, S.secrets_dir)

    # Composition root: concrete adapters are registered here; RunService sees
    # only the provider-neutral AIProviderAdapter contract.
    installed_providers = providers if providers is not None else (
        [provider] if provider is not None else [EdenAIProvider(S.edenai_base_url), OpenAICompatibleProvider(), OpenAIProvider(), AnthropicProvider(), GeminiProvider()]
    )
    if not installed_providers:
        raise ValueError("At least one AI provider adapter must be registered.")
    provider_registry = ProviderRegistry()
    for installed_provider in installed_providers:
        provider_registry.register(
            installed_provider,
            display_name=("Eden AI" if getattr(installed_provider, "name", "") == "edenai" else None),
        )
    default_provider_id = (
        getattr(provider, "name", S.ai_default_provider)
        if provider is not None
        else S.ai_default_provider
    )
    if not provider_registry.contains(default_provider_id):
        raise ValueError(f"Default AI provider '{default_provider_id}' is not registered.")
    ps = ProviderSettings(box, provider_registry, default_provider_id, S.ai_default_model)
    adapter = AIProviderAdapter(ps, S.ai_timeout_s)
    runs = RunService(S, lambda: connect(S.db_path), registry, store, adapter)
    runs.recover_interrupted(conn0)
    conn0.close()
    container = Container(S, lambda: connect(S.db_path), registry, store, ps, adapter, runs)

    async def healthz(request: Request):
        return JSONResponse({"ok": True})

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            runs.shutdown()

    routes = [Route("/healthz", healthz)] + _routes(container) + [_static_route(S.static_dir)]
    app = Starlette(routes=routes, lifespan=lifespan)
    app.add_middleware(SecurityHeaders)
    app.state.container = container
    return app
