"""Agent Skills Engine run executor.

One *run* = one turn of ONE skill for ONE stage. The executor:

  1. loads only the active skill (+ the resources this operation needs) from the verified, pinned pack;
  2. builds the layered context package and the Focus Contract (both recorded for audit);
  3. calls the AI Provider Adapter (server side only; this module never sees the API key);
  4. parses + validates the reply deterministically (envelope, stage rules, document rules), with a bounded repair loop;
  5. persists everything in ONE transaction (message, questions, memory, decisions, document versions, runtime, events).

It can NOT approve anything or change a stage: the Workflow Engine does that, and only after the user's explicit approval.
The user's own answer/message is already committed to the database before a run is ever queued (spec 7.4), so a provider
failure can never lose it.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from ..config import Settings
from ..core.errors import ApiError, conflict, not_found
from ..core.util import jdump, jload, new_id, now, rows, sha256_hex
from ..db.conn import tx
from ..services import decisions as dec_svc
from ..services import documents as docs
from ..services import index as ctx_index
from ..services import qa, state, workflow
from ..services.events import emit
from ..services.skills_registry import SkillIntegrityError, SkillRegistry
from ..services.store import FileStore
from ..ai.settings import AIProviderAdapter
from ..ai.provider import ProviderError
from . import context_builder, protocol
from . import validators as V
from .validators import interview as v_interview
from .validators import plan as v_plan

MAX_REPAIRS = 2
MAX_TOKENS = {"interview": 3500, "idea-refine": 9000, "spec": 16000, "planning": 16000}
BUZZ = ("scalable", "modern", "robust", "clean", "best practice", "standard way", "the usual", "whatever",
        "قابل للتوسع", "حديث", "عصري", "المعتاد", "الطريقة القياسية", "أي شيء", "ما تراه", "كما تشاء")

BEGIN_TEXT = {
    "interview": "Begin the interview. Write your initial HYPOTHESIS with an honest CONFIDENCE (and the reason for uncertainty), then ask your FIRST question with your GUESS.",
    "idea-refine": "Begin Phase 1 (Understand & Expand) from the APPROVED Statement of Intent. Do not re-interview.",
    "spec": "Begin the specification process: Phase 0 scope check and ASSUMPTIONS I'M MAKING, from the approved intent and idea refinement.",
    "planning": "Begin planning (read-only) from the APPROVED specification. No repository is attached.",
}
CONTINUE_TEXT = ("Continue. Respond to the user's latest input exactly as the skill prescribes for this point of the process. "
                 "Do not repeat answered questions. Return the single JSON object of the platform protocol.")


def is_vague(text: str) -> bool:
    t = (text or "").strip().lower()
    return len(t) < 12 or any(b in t for b in BUZZ)


class RunService:
    def __init__(self, settings: Settings, connect: Callable[[], sqlite3.Connection], registry: SkillRegistry, store: FileStore,
                 adapter: AIProviderAdapter):
        self.s, self._connect, self.registry, self.store = settings, connect, registry, store
        self.adapter = adapter
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent-run")
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ lifecycle
    def recover_interrupted(self, conn: sqlite3.Connection) -> int:
        """Runs that were queued/running when the process stopped can never finish: mark them so a new run is possible."""
        n = 0
        for r in conn.execute("SELECT id, project_id FROM agent_runs WHERE status IN ('queued','running')").fetchall():
            with tx(conn):
                conn.execute("UPDATE agent_runs SET status='interrupted', error_code='server_restart', finished_at=? WHERE id=?", (now(), r["id"]))
                emit(conn, r["project_id"], "AgentRunInterrupted", "agent_run", r["id"], {"reason": "server_restart"})
                state.rebuild(conn, r["project_id"])
            n += 1
        return n

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=False)

    # ------------------------------------------------------------------- enqueue
    def enqueue(self, conn: sqlite3.Connection, project_id: str, stage_key: str, user_id: str, retry_of: str | None = None) -> dict:
        provider_id = self.adapter.provider_id_for(conn, user_id)
        self.adapter.require_ready(conn, user_id, provider_id)
        model = self.adapter.model_for(conn, user_id, provider_id)
        stage = docs.stage_row(conn, project_id, stage_key)
        if not stage:
            raise not_found("المرحلة")
        with tx(conn):
            stage = docs.stage_row(conn, project_id, stage_key)
            proj = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            if stage["status"] != "active" or proj["current_stage_id"] != stage["id"]:
                raise conflict("not_active", "هذه المرحلة ليست المرحلة النشطة حاليًا")
            if workflow._active_run(conn, project_id):
                raise conflict("run_active", "هناك تشغيل للمهارة قيد التنفيذ بالفعل")
            rt = jload(stage["runtime"], {})
            if rt.get("plan_conflict"):
                raise conflict("plan_conflict", "يوجد تعارض مع خطة سابقة غير مكتملة؛ يلزم قرارك أولًا")
            sv = conn.execute("SELECT * FROM skill_versions WHERE id=?", (stage["skill_version_id"],)).fetchone()
            if sv["availability"] != "available":
                raise ApiError(503, "skill_unavailable", "فشل التحقق من سلامة ملفات المهارة؛ لا يمكن تشغيلها")
            last = conn.execute("SELECT * FROM messages WHERE stage_id=? ORDER BY sequence_number DESC LIMIT 1", (stage["id"],)).fetchone()
            has_assistant = conn.execute("SELECT 1 FROM messages WHERE stage_id=? AND role='assistant'", (stage["id"],)).fetchone() is not None
            if not has_assistant:
                op, trigger = "begin", None
                idem = f"begin:{stage['id']}:{conn.execute('SELECT COUNT(*) FROM agent_runs WHERE stage_id=?', (stage['id'],)).fetchone()[0]}"
            elif last["role"] == "user":
                op, trigger, idem = "continue", last["id"], f"turn:{last['id']}"
                prior = conn.execute("SELECT * FROM agent_runs WHERE project_id=? AND idempotency_key=?", (project_id, idem)).fetchone()
                if prior and prior["status"] in ("queued", "running", "succeeded"):
                    return self.view(conn, prior["id"]) | {"replayed": True}
                if prior:                                  # failed/interrupted earlier → a new attempt with a fresh key
                    idem = f"{idem}:r{conn.execute('SELECT COUNT(*) FROM agent_runs WHERE project_id=? AND idempotency_key LIKE ?', (project_id, idem + '%')).fetchone()[0]}"
            else:
                raise conflict("nothing_to_do", "لا يوجد إدخال جديد منك للرد عليه؛ أجب أو اكتب رسالة أولًا")
            rid = new_id()
            conn.execute(
                "INSERT INTO agent_runs(id,project_id,stage_id,conversation_id,trigger_message_id,operation,status,request_status,response_status,attempt,repair_count,"
                "skill_version_id,provider_id,model,usage,context_manifest,validation,idempotency_key,retry_of,created_at) VALUES (?,?,?,?,?,?,'queued','pending','none',1,0,?,?,?,'{}','{}','{}',?,?,?)",
                (rid, project_id, stage["id"], conn.execute("SELECT id FROM conversations WHERE stage_id=?", (stage["id"],)).fetchone()["id"],
                 trigger, op, stage["skill_version_id"], provider_id, model, idem, retry_of, now()))
            emit(conn, project_id, "AgentRunQueued", "agent_run", rid, {"stage": stage_key, "operation": op}, actor="user")
            state.rebuild(conn, project_id)
        if self.s.sync_runs:
            self._execute(rid)
        else:
            self._pool.submit(self._execute, rid)
        return self.view(conn, rid)

    # --------------------------------------------------------------------- views
    def view(self, conn, run_id: str) -> dict:
        r = conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
        if not r:
            raise not_found("التشغيل")
        d = dict(r)
        st = conn.execute("SELECT stage_key FROM stages WHERE id=?", (d["stage_id"],)).fetchone()
        return {"id": d["id"], "project_id": d["project_id"], "stage_key": st["stage_key"], "operation": d["operation"], "status": d["status"],
                "request_status": d["request_status"], "response_status": d["response_status"], "attempt": d["attempt"], "repair_count": d["repair_count"],
                "error_code": d["error_code"], "error_message": d["error_message"], "provider_id": d["provider_id"], "model": d["model"], "usage": jload(d["usage"], {}),
                "validation": jload(d["validation"], {}), "created_at": d["created_at"], "started_at": d["started_at"], "finished_at": d["finished_at"],
                "retry_of": d["retry_of"], "trigger_message_id": d["trigger_message_id"]}

    def list_runs(self, conn, project_id: str, stage_key: str | None = None) -> list[dict]:
        sql, args = "SELECT r.id FROM agent_runs r JOIN stages s ON s.id=r.stage_id WHERE r.project_id=?", [project_id]
        if stage_key:
            sql += " AND s.stage_key=?"
            args.append(stage_key)
        return [self.view(conn, r["id"]) for r in conn.execute(sql + " ORDER BY r.created_at DESC LIMIT 100", args)]

    # ----------------------------------------------------------- stage run context
    @staticmethod
    def _user_msg_after(conn, stage_id: str, seq: int | None) -> bool:
        if seq is None:
            return False
        return conn.execute("SELECT 1 FROM messages WHERE stage_id=? AND role='user' AND sequence_number>?", (stage_id, seq)).fetchone() is not None

    def _validator_ctx(self, conn, stage) -> dict:
        key, rt = stage["stage_key"], jload(stage["runtime"], {})
        qs = rows(conn.execute("SELECT question_text,status FROM questions WHERE stage_id=? ORDER BY created_at, ordinal", (stage["id"],)))
        answered = sum(1 for q in qs if q["status"] == "answered")
        ctx: dict = {"answered_count": answered, "previous_questions": [q["question_text"] for q in qs]}
        if key == "interview":
            last = conn.execute("SELECT a.answer_text FROM answers a WHERE a.stage_id=? ORDER BY a.created_at DESC LIMIT 1", (stage["id"],)).fetchone()
            ctx["vague_last_answer"] = bool(last and is_vague(last["answer_text"]))
            ctx["restate_pending_approval"] = bool(rt.get("restated"))
            ctx["stage_completed"] = stage["status"] == "completed"
        elif key == "idea-refine":
            ctx["phase_history"] = rt.get("phase_history", [])
            ctx["variations_given"] = bool(rt.get("variations_given"))
            ctx["user_reacted_since_variations"] = self._user_msg_after(conn, stage["id"], rt.get("variations_seq"))
            ctx["user_reacted_since_directions"] = self._user_msg_after(conn, stage["id"], rt.get("directions_seq"))
        elif key == "spec":
            ctx["assumptions_shown"] = bool(rt.get("assumptions_shown"))
            ctx["user_reacted_since_assumptions"] = self._user_msg_after(conn, stage["id"], rt.get("assumptions_seq"))
            ctx["decomposition"] = bool(rt.get("decomposition"))
            ctx["map_status"] = rt.get("map_status")
            ctx["module_ids"] = [m["id"] for m in rt.get("modules", [])] if rt.get("map_status") == "approved" else []
        return ctx

    @staticmethod
    def _resource_phase(stage) -> str:
        rt = jload(stage["runtime"], {})
        if stage["stage_key"] != "idea-refine":
            return "*"
        if not rt.get("variations_given"):
            return "understand_expand"
        if not rt.get("directions_given"):
            return "evaluate_converge"
        return "sharpen_ship"

    def _compose(self, skill: dict, stage_key: str, ctxpkg: dict, op: str) -> list[dict]:
        system = [protocol.COMMON, protocol.STAGE_ADDENDA[stage_key],
                  f'<skill id="{skill["skill_id"]}" version="{skill["version"]}" file="SKILL.md" note="verbatim upstream text">\n{skill["files"]["SKILL.md"]}\n</skill>']
        for rel, text in skill["files"].items():
            if rel != "SKILL.md":
                system.append(f'<skill_resource skill="{skill["skill_id"]}" path="{rel}" note="verbatim upstream text">\n{text}\n</skill_resource>')
        instr = BEGIN_TEXT[stage_key] if op == "begin" else CONTINUE_TEXT
        user = f"{ctxpkg['text']}\n\n# TASK\n{instr}\nReturn exactly one JSON object (platform protocol). User-facing text in Arabic."
        return [{"role": "system", "content": "\n\n".join(system)}, {"role": "user", "content": user}]

    # ---------------------------------------------------------------- execution
    def _execute(self, run_id: str) -> None:
        conn = self._connect()
        try:
            self._execute_inner(conn, run_id)
        except Exception as e:  # noqa: BLE001 — a run must always end in a recorded state; never leak internals
            try:
                traceback.print_exc()
                self._fail(conn, run_id, "internal_error", "حدث خطأ داخلي أثناء تشغيل المهارة", type(e).__name__)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        finally:
            conn.close()

    def _fail(self, conn, run_id: str, code: str, message: str, detail: str | None = None, request_failed: bool = False,
              response_status: str | None = None, validation: dict | None = None, repairs: int | None = None) -> None:
        with tx(conn):
            r = conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
            if r["status"] not in ("queued", "running"):
                return
            conn.execute("UPDATE agent_runs SET status='failed', error_code=?, error_message=?, request_status=CASE WHEN ? THEN 'failed' ELSE request_status END, "
                         "response_status=COALESCE(?,response_status), validation=COALESCE(?,validation), repair_count=COALESCE(?,repair_count), finished_at=? WHERE id=?",
                         (code, message[:500], 1 if request_failed else 0, response_status, jdump(validation) if validation else None, repairs, now(), run_id))
            emit(conn, r["project_id"], "AgentRunFailed", "agent_run", run_id, {"code": code, "detail": detail}, actor="system")
            state.rebuild(conn, r["project_id"])

    def _execute_inner(self, conn, run_id: str) -> None:
        with tx(conn):
            run = conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
            if run["status"] != "queued":
                return
            conn.execute("UPDATE agent_runs SET status='running', started_at=? WHERE id=?", (now(), run_id))
        stage = conn.execute("SELECT * FROM stages WHERE id=?", (run["stage_id"],)).fetchone()
        proj = conn.execute("SELECT * FROM projects WHERE id=?", (run["project_id"],)).fetchone()
        key, uid = stage["stage_key"], proj["owner_id"]

        try:
            skill = self.registry.load_for_operation(conn, run["skill_version_id"], self._resource_phase(stage))
        except SkillIntegrityError as e:
            return self._fail(conn, run_id, "skill_integrity", f"فشل التحقق من ملفات المهارة: {e}")
        focus = context_builder.focus_contract(conn, proj["id"], stage, run["operation"], {"skill_id": skill["skill_id"], "version": skill["version"]}, "")
        ctxpkg = context_builder.build(conn, self.store, proj["id"], stage, focus, self.s.context_char_budget)
        with tx(conn):
            conn.execute("INSERT INTO focus_contracts(id,project_id,stage_id,agent_run_id,contract,created_at) VALUES (?,?,?,?,?,?)",
                         (new_id(), proj["id"], stage["id"], run_id, jdump(focus), now()))
            conn.execute("UPDATE agent_runs SET context_manifest=? WHERE id=?",
                         (jdump({"layers": ctxpkg["layers_used"], "items": ctxpkg["manifest"], "chars": ctxpkg["chars"],
                                 "skill_files": skill["checksums"]}), run_id))
        messages = self._compose(skill, key, ctxpkg, run["operation"])
        vctx = self._validator_ctx(conn, stage)

        env, report, violations, result, repairs = None, None, [], None, 0
        for attempt in range(MAX_REPAIRS + 1):
            with tx(conn):
                conn.execute("UPDATE agent_runs SET request_status='sent', repair_count=? WHERE id=?", (repairs, run_id))
            try:
                result = self.adapter.complete(
                    conn, uid, messages, max_tokens=MAX_TOKENS[key],
                    provider_id=run["provider_id"], model=run["model"],
                )
            except ProviderError as e:
                return self._fail(conn, run_id, e.code, e.message, e.detail if e.code == "provider_error" else None, request_failed=True, repairs=repairs)
            except ApiError as e:
                return self._fail(conn, run_id, e.code, e.message, request_failed=True, repairs=repairs)
            with tx(conn):
                conn.execute("UPDATE agent_runs SET response_status='received', model=?, usage=? WHERE id=?", (result.model, jdump(result.usage), run_id))
            self.store.write_blob(proj["id"], f"{run_id}-attempt{attempt}.json", result.text)
            raw_env = V.extract_json(result.text)
            report, env, violations = V.validate_envelope(raw_env, V.STAGE_DOC_TYPES[key])
            if report.ok:
                report.merge(V.STAGE_TURN_VALIDATORS[key](env, vctx))
            if report.ok:
                break
            if attempt == MAX_REPAIRS:
                return self._fail(conn, run_id, "validation_failed", "تعذّر الحصول على مخرج صالح من المهارة بعد محاولات التصحيح: " + report.summary()[:300],
                                  response_status="rejected", validation=report.to_dict(), repairs=repairs)
            repairs += 1
            problems = "\n".join(f"- [{e['code']}] {e['message']}" for e in report.errors[:12])
            messages = messages + [{"role": "assistant", "content": result.text[:20000]},
                                   {"role": "user", "content": "VALIDATION FAILED. Fix exactly these problems and return the corrected single JSON object "
                                                              f"(nothing else):\n{problems}"}]
        self._persist(conn, run, stage, proj, env, ctxpkg, skill, report, violations, repairs, vctx)

    # ------------------------------------------------------------------ persist
    def _persist(self, conn, run, stage, proj, env: dict, ctxpkg: dict, skill: dict, report, violations: list[str], repairs: int, vctx: dict) -> None:
        key, pid, sid = stage["stage_key"], proj["id"], stage["id"]
        with tx(conn):
            cur_run = conn.execute("SELECT status FROM agent_runs WHERE id=?", (run["id"],)).fetchone()
            cur_stage = conn.execute("SELECT status FROM stages WHERE id=?", (sid,)).fetchone()
            if cur_run["status"] != "running" or cur_stage["status"] != "active":
                conn.execute("UPDATE agent_runs SET status='failed', error_code='stage_changed', error_message='تغيرت حالة المرحلة أثناء التشغيل؛ لم يُحفظ الناتج', finished_at=? WHERE id=?", (now(), run["id"]))
                return
            conv = conn.execute("SELECT id FROM conversations WHERE stage_id=?", (sid,)).fetchone()
            st = env.get("stage", {})
            hyp = env.get("hypothesis") if isinstance(env.get("hypothesis"), dict) else None
            kind = self._kind(key, env)
            meta = {"hypothesis": hyp, "analysis": env.get("analysis"), "contradictions": env.get("contradictions") or [], "stage": st,
                    "violations": violations, "repairs": repairs, "run_id": run["id"], "ready_for_review": env["ready_for_review"]}
            msg = qa.append_message(conn, conv["id"], pid, sid, "assistant", env["message"], kind, meta, None, run["id"])
            emit(conn, pid, "AssistantMessageSaved", "message", msg["id"], {"kind": kind, "run_id": run["id"]}, actor="assistant")

            self._store_hypothesis(conn, pid, sid, hyp, msg["id"])
            self._store_questions(conn, pid, sid, conv["id"], msg["id"], key, env, hyp)
            self._store_memory(conn, pid, sid, env, ctxpkg, violations)
            for d in env.get("decisions", []):
                dec_svc.propose(conn, pid, sid, d["key"], d["title"], d["description"], d.get("rationale", ""), msg["id"])
            doc_info = self._store_documents(conn, pid, stage, proj, env, ctxpkg, skill, report, run, msg)
            patch = self._runtime_patch(conn, stage, env, msg, doc_info)
            if patch:
                workflow._set_runtime(conn, sid, patch)
            conn.execute("UPDATE agent_runs SET status='succeeded', response_status='validated', validation=?, repair_count=?, finished_at=? WHERE id=?",
                         (jdump(report.to_dict()), repairs, now(), run["id"]))
            conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now(), pid))
            emit(conn, pid, "AgentRunSucceeded", "agent_run", run["id"], {"stage": key, "kind": kind, "repairs": repairs, "documents": doc_info["created"]}, actor="system")
            state.rebuild(conn, pid)

    @staticmethod
    def _kind(key: str, env: dict) -> str:
        st = env.get("stage", {})
        if key == "interview":
            return st.get("kind", "question")
        if key == "idea-refine":
            return st.get("phase", "text")
        if key == "spec":
            return st.get("step", "text")
        return "plan" if env.get("documents") else "text"

    @staticmethod
    def _store_hypothesis(conn, pid, sid, hyp, mid) -> None:
        if not hyp or not str(hyp.get("text", "")).strip():
            return
        prev = conn.execute("SELECT id,version FROM project_memory WHERE project_id=? AND memory_type='hypothesis' AND status='active' ORDER BY version DESC LIMIT 1", (pid,)).fetchone()
        if prev:
            conn.execute("UPDATE project_memory SET status='superseded', updated_at=? WHERE project_id=? AND memory_type='hypothesis' AND status='active'", (now(), pid))
        mem_id, ts = new_id(), now()
        text = str(hyp["text"]).strip()
        if hyp.get("reason"):
            text += f"\n(سبب عدم اليقين: {str(hyp['reason']).strip()})"
        conn.execute("INSERT INTO project_memory(id,project_id,stage_id,memory_type,content,source_type,source_id,confidence,status,version,supersedes_id,created_at,updated_at) "
                     "VALUES (?,?,?,'hypothesis',?,'message',?,?,'active',?,?,?,?)",
                     (mem_id, pid, sid, text, mid, hyp.get("confidence") if isinstance(hyp.get("confidence"), int) else None,
                      (prev["version"] + 1) if prev else 1, prev["id"] if prev else None, ts, ts))
        ctx_index.upsert(conn, pid, "hypothesis", "memory", mem_id, 1, "فرضية المساعد", text, stage_id=sid, approval_state="unreviewed")

    @staticmethod
    def _store_questions(conn, pid, sid, cid, mid, key, env, hyp) -> None:
        qs = env.get("questions", [])
        if not qs:
            return
        if key == "interview":      # one question at a time: a new question supersedes (never deletes) an unanswered one
            for old in conn.execute("SELECT id FROM questions WHERE stage_id=? AND status='pending'", (sid,)).fetchall():
                conn.execute("UPDATE questions SET status='skipped', updated_at=? WHERE id=?", (now(), old["id"]))
                emit(conn, pid, "QuestionSuperseded", "question", old["id"], {"reason": "new question asked"}, actor="system")
        base = conn.execute("SELECT COALESCE(MAX(ordinal),0) FROM questions WHERE stage_id=?", (sid,)).fetchone()[0]
        for i, q in enumerate(qs, 1):
            qid, ts = new_id(), now()
            conf = hyp.get("confidence") if hyp and isinstance(hyp.get("confidence"), int) else None
            conn.execute(
                "INSERT INTO questions(id,project_id,stage_id,conversation_id,message_id,question_text,hypothesis,guess,reason,confidence,status,source,topic,ordinal,probe,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,'pending','ai',?,?,?,?,?)",
                (qid, pid, sid, cid, mid, q["text"].strip(), (hyp or {}).get("text") if key == "interview" else None, (q.get("guess") or "").strip() or None,
                 (q.get("reason") or (hyp or {}).get("reason") or "").strip() or None, conf, (q.get("topic") or None), base + i, 1 if q.get("probe") else 0, ts, ts))
            ctx_index.upsert(conn, pid, "open_question", "question", qid, 1, q["text"][:200], q["text"] + "\n" + (q.get("guess") or ""), stage_id=sid, question_id=qid, approval_state="none")
            emit(conn, pid, "QuestionAsked", "question", qid, {"stage": key, "probe": bool(q.get("probe"))}, actor="assistant")

    @staticmethod
    def _store_memory(conn, pid, sid, env, ctxpkg, violations) -> None:
        valid_refs = {ref for (_t, ref, _v) in ctxpkg["provenance"]}
        items = list(env.get("memory", []))
        items += [{"type": "contradiction", "content": c} for c in (env.get("contradictions") or []) if isinstance(c, str) and c.strip()]
        for m in items:
            mtype, content = m["type"], m["content"].strip()
            if mtype == "hypothesis":
                continue
            if mtype == "fact" and str(m.get("source_ref", "")) not in valid_refs:
                mtype = "assumption"                      # a "fact" without a verifiable source is an assumption (never promote)
                violations.append("fact_without_source")
            if conn.execute("SELECT 1 FROM project_memory WHERE project_id=? AND memory_type=? AND content=? AND status IN ('active','open')", (pid, mtype, content)).fetchone():
                continue
            mem_id, ts = new_id(), now()
            status = "open" if mtype in ("open_question", "contradiction") else "active"
            conf = m.get("confidence") if isinstance(m.get("confidence"), int) and 0 <= m.get("confidence") <= 100 else None
            conn.execute("INSERT INTO project_memory(id,project_id,stage_id,memory_type,content,source_type,source_id,confidence,status,version,created_at,updated_at) "
                         "VALUES (?,?,?,?,?,'agent_run',?,?,?,1,?,?)",
                         (mem_id, pid, sid, mtype, content[:4000], str(m.get("source_ref") or "") or sid, conf, status, ts, ts))
            ctx_index.upsert(conn, pid, mtype, "memory", mem_id, 1, content[:120], content, stage_id=sid, approval_state="unreviewed")

    def _store_documents(self, conn, pid, stage, proj, env, ctxpkg, skill, report, run, msg) -> dict:
        key, sid = stage["stage_key"], stage["id"]
        created: list[dict] = []
        st = env.get("stage", {})
        new_docs: list[tuple[str, str | None, str, str, str]] = []     # (type, module, content, summary, status)
        ready = env["ready_for_review"]
        if key == "interview" and st.get("kind") == "restate":
            new_docs.append(("statement_of_intent", None, v_interview.render_statement_of_intent(st["statement_of_intent"]), "بيان النية المقترح للاعتماد", "review"))
        for d in env.get("documents", []):
            status = "review" if (ready or d["type"] == "capability_map") else "draft"
            new_docs.append((d["type"], d.get("module_id"), d["content"], d.get("change_summary") or f"إنتاج من المهارة ({skill['skill_id']})", status))

        if key == "planning" and new_docs:
            prev = conn.execute("SELECT * FROM documents WHERE project_id=? AND file_path=?", (pid, docs.canonical_path("plan"))).fetchone()
            prev_ok = docs.approved_version(conn, prev["id"]) if prev else None
            if prev_ok and v_plan.unchecked_count(docs.read_content(conn, self.store, prev_ok["id"])) > 0 and st.get("plan_intent") != "revise":
                blob = self.store.write_blob(pid, f"{run['id']}-plan-stash.json", jdump(
                    {"docs": [{"type": t, "module_id": m, "content": c, "summary": s, "status": stt} for (t, m, c, s, stt) in new_docs],
                     "provenance": ctxpkg["provenance"], "message_id": msg["id"], "run_id": run["id"], "skill_version_id": run["skill_version_id"]}))
                return {"created": [], "plan_conflict": {"blob": blob, "run_id": run["id"], "message_id": msg["id"], "types": [t for (t, *_r) in new_docs]}}
        for (dtype, module, content, summary, status) in new_docs:
            doc = docs.ensure_document(conn, pid, dtype, module)
            v = docs.create_version(conn, self.store, pid, doc["id"], content, "assistant", summary, agent_run_id=run["id"],
                                    skill_version_id=run["skill_version_id"], source_message_id=msg["id"], validation=report.to_dict(),
                                    status=status, provenance=ctxpkg["provenance"])
            created.append({"type": dtype, "module_id": module, "document_id": doc["id"], "version_id": v["id"], "version": v["version_number"], "status": status})
        return {"created": created}

    @staticmethod
    def _runtime_patch(conn, stage, env, msg, doc_info) -> dict:
        key, st = stage["stage_key"], env.get("stage", {})
        rt = jload(stage["runtime"], {})
        patch: dict = {}
        if key == "interview":
            patch["restated"] = st.get("kind") == "restate"
            if st.get("kind") == "step_back":
                patch["step_back"] = True
        elif key == "idea-refine":
            phase = st.get("phase")
            hist = list(rt.get("phase_history", []))
            if phase not in hist:
                hist.append(phase)
            patch["phase_history"] = hist
            if phase == "understand_expand" and st.get("variations"):
                patch.update(variations_given=True, variations_seq=msg["sequence_number"], user_reacted=False)
            if phase == "evaluate_converge":
                patch.update(directions_given=True, directions_seq=msg["sequence_number"], user_reacted=False)
            if phase == "sharpen_ship":
                patch["user_reacted"] = True
        elif key == "spec":
            step = st.get("step")
            if step == "assumptions":
                patch.update(assumptions_shown=True, assumptions_seq=msg["sequence_number"], decomposition=bool(st.get("decomposition")),
                             modules_preview=st.get("modules") or [])
            elif step == "capability_map":
                patch["map_status"] = "proposed"
        elif key == "planning":
            if doc_info.get("plan_conflict"):
                patch["plan_conflict"] = doc_info["plan_conflict"]
        return patch


# ---------------------------------------------------------------- plan conflict
def resolve_plan_conflict(conn, store: FileStore, project_id: str, decision: str, user_id: str) -> dict:
    """The user decides what happens to a new plan that would replace an existing, unfinished one."""
    if decision not in ("replace", "keep"):
        raise ApiError(400, "decision_invalid", "القرار يجب أن يكون replace أو keep")
    with tx(conn):
        stage = docs.stage_row(conn, project_id, "planning")
        rt = jload(stage["runtime"], {})
        pc = rt.get("plan_conflict")
        if not pc:
            raise conflict("no_conflict", "لا يوجد تعارض معلّق")
        created = []
        if decision == "replace":
            stash = json.loads(store.read(pc["blob"]))
            for d in stash["docs"]:
                doc = docs.ensure_document(conn, project_id, d["type"], d.get("module_id"))
                v = docs.create_version(conn, store, project_id, doc["id"], d["content"], "assistant", d["summary"] + " (بعد قرار الاستبدال)",
                                        agent_run_id=stash["run_id"], skill_version_id=stash["skill_version_id"], source_message_id=stash["message_id"],
                                        status=d["status"], provenance=[tuple(p) for p in stash["provenance"]])
                created.append({"type": d["type"], "version_id": v["id"], "version": v["version_number"]})
        workflow._set_runtime(conn, stage["id"], {"plan_conflict": None})
        emit(conn, project_id, "PlanConflictResolved", "stage", stage["id"], {"decision": decision, "created": created}, actor="user")
        state.rebuild(conn, project_id)
    return {"decision": decision, "created": created}
