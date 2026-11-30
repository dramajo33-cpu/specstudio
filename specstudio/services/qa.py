"""Questions, answers and messages. Immediate-save pipeline (spec 7.4): validate → idempotency → ONE transaction → confirm."""
from __future__ import annotations

import sqlite3

from ..core.errors import ApiError, bad, conflict, not_found
from ..core.util import jdump, jload, new_id, now, rows, sha256_hex
from ..db.conn import tx
from . import documents as docs
from . import index as ctx_index
from . import state, workflow
from .events import emit

CLASSES = ("unreviewed", "confirmed", "assumption", "suggestion")
MAX_TEXT = 20000


def append_message(conn, conversation_id: str, project_id: str, stage_id: str, role: str, content: str, kind: str = "text",
                   meta: dict | None = None, idem: str | None = None, agent_run_id: str | None = None) -> dict:
    assert conn.in_transaction
    seq = conn.execute("SELECT COALESCE(MAX(sequence_number),0)+1 FROM messages WHERE conversation_id=?", (conversation_id,)).fetchone()[0]
    mid = new_id()
    conn.execute("INSERT INTO messages(id,conversation_id,project_id,stage_id,role,content,sequence_number,created_at,status,idempotency_key,kind,meta,agent_run_id) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (mid, conversation_id, project_id, stage_id, role, content, seq, now(), "saved" if role == "user" else "complete", idem, kind, jdump(meta or {}), agent_run_id))
    conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now(), conversation_id))
    return dict(conn.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone())


def _idem_lookup(conn, user_id, scope, key, payload_hash):
    r = conn.execute("SELECT response FROM idempotency_records WHERE user_id=? AND scope=? AND idem_key=?", (user_id, scope, key)).fetchone()
    if not r:
        return None
    resp = jload(r["response"], {})
    if resp.get("_hash") != payload_hash:
        raise conflict("idempotency_mismatch", "مفتاح الإرسال مستخدم سابقًا مع محتوى مختلف")
    resp.pop("_hash", None)
    resp["replayed"] = True
    return resp


def _idem_store(conn, user_id, scope, key, payload_hash, response):
    conn.execute("INSERT INTO idempotency_records(user_id,scope,idem_key,response,created_at) VALUES (?,?,?,?,?)",
                 (user_id, scope, key, jdump({**response, "_hash": payload_hash}), now()))


def _check_key(key):
    if not isinstance(key, str) or not (8 <= len(key) <= 100):
        raise bad("idempotency_key_required", "مفتاح الإرسال (idempotencyKey) مطلوب لمنع التكرار عند إعادة المحاولة")


def save_answer(conn, project_id: str, question_id: str, text: str, classification: str | None, idem: str, user_id: str) -> dict:
    _check_key(idem)
    text = (text or "").strip()
    if not text:
        raise bad("empty_answer", "الإجابة فارغة")
    if len(text) > MAX_TEXT:
        raise ApiError(413, "answer_too_long", "الإجابة أطول من الحد المسموح")
    if classification is not None and classification not in CLASSES:
        raise bad("classification_invalid", f"التصنيف يجب أن يكون أحد: {', '.join(CLASSES)}")
    scope = f"answer:{question_id}"
    h = sha256_hex(f"{text}\0{classification}")
    with tx(conn):
        prior = _idem_lookup(conn, user_id, scope, idem, h)
        if prior:
            return prior
        q = conn.execute("SELECT * FROM questions WHERE id=? AND project_id=?", (question_id, project_id)).fetchone()
        if not q:
            raise not_found("السؤال")
        if q["status"] == "cancelled":
            raise conflict("question_cancelled", "السؤال أُلغي ولا يقبل إجابات")
        stage = conn.execute("SELECT * FROM stages WHERE id=?", (q["stage_id"],)).fetchone()
        if stage["status"] == "locked":
            raise conflict("stage_locked", "مرحلة هذا السؤال مقفلة")
        conv = conn.execute("SELECT * FROM conversations WHERE stage_id=?", (stage["id"],)).fetchone()
        msg = append_message(conn, conv["id"], project_id, stage["id"], "user", text, "answer", {"question_id": question_id}, idem)
        ver = conn.execute("SELECT COALESCE(MAX(version),0)+1 FROM answers WHERE question_id=?", (question_id,)).fetchone()[0]
        aid = new_id()
        conn.execute("INSERT INTO answers(id,question_id,project_id,stage_id,answer_text,classification,classified_by,version,message_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (aid, question_id, project_id, stage["id"], text, classification or "unreviewed", "user" if classification else "system", ver, msg["id"], now()))
        conn.execute("UPDATE questions SET status='answered', updated_at=? WHERE id=?", (now(), question_id))
        _index_answer(conn, project_id, stage["id"], q, aid, text, classification or "unreviewed", ver)
        emit(conn, project_id, "AnswerSaved" if ver == 1 else "AnswerEdited", "answer", aid, {"question_id": question_id, "version": ver}, actor="user")
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now(), project_id))
        impact = workflow.impact_for_answer(conn, project_id, question_id) if ver > 1 else None
        state.rebuild(conn, project_id)
        resp = {"saved": True, "message_id": msg["id"], "answer_id": aid, "answer_version": ver, "question_id": question_id,
                "stage_key": stage["stage_key"], "impact": impact, "replayed": False}
        _idem_store(conn, user_id, scope, idem, h, resp)
    return resp


def _index_answer(conn, project_id, stage_id, q, aid, text, classification, ver):
    kind = {"confirmed": "fact", "assumption": "assumption", "suggestion": "suggestion"}.get(classification, "note")
    state_ = {"confirmed": "confirmed"}.get(classification, "unreviewed")
    ctx_index.upsert(conn, project_id, kind, "answer", q["id"], ver, q["question_text"][:200], text, stage_id=stage_id, question_id=q["id"], approval_state=state_)


def save_message(conn, project_id: str, stage_key: str, text: str, idem: str, user_id: str) -> dict:
    _check_key(idem)
    text = (text or "").strip()
    if not text:
        raise bad("empty_message", "الرسالة فارغة")
    if len(text) > MAX_TEXT:
        raise ApiError(413, "message_too_long", "الرسالة أطول من الحد المسموح")
    scope = f"message:{stage_key}"
    h = sha256_hex(text)
    with tx(conn):
        prior = _idem_lookup(conn, user_id, scope, idem, h)
        if prior:
            return prior
        stage = docs.stage_row(conn, project_id, stage_key)
        if not stage:
            raise not_found("المرحلة")
        if stage["status"] != "active":
            raise conflict("stage_not_active", "المرحلة ليست نشطة")
        conv = conn.execute("SELECT * FROM conversations WHERE stage_id=?", (stage["id"],)).fetchone()
        msg = append_message(conn, conv["id"], project_id, stage["id"], "user", text, "text", {}, idem)
        patch = {"user_reacted": True}
        if stage_key == "interview":
            patch["restated"] = False      # any reply to a Statement of Intent re-opens the interview: approval needs a fresh, explicit restate
        workflow._set_runtime(conn, stage["id"], patch)
        emit(conn, project_id, "MessageSaved", "message", msg["id"], {"stage": stage_key}, actor="user")
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now(), project_id))
        state.rebuild(conn, project_id)
        resp = {"saved": True, "message_id": msg["id"], "stage_key": stage_key, "replayed": False}
        _idem_store(conn, user_id, scope, idem, h, resp)
    return resp


def set_classification(conn, project_id: str, answer_id: str, classification: str, user_id: str) -> dict:
    if classification not in CLASSES:
        raise bad("classification_invalid", "تصنيف غير صالح")
    with tx(conn):
        a = conn.execute("SELECT * FROM answers WHERE id=? AND project_id=?", (answer_id, project_id)).fetchone()
        if not a:
            raise not_found("الإجابة")
        latest = conn.execute("SELECT MAX(version) FROM answers WHERE question_id=?", (a["question_id"],)).fetchone()[0]
        conn.execute("UPDATE answers SET classification=?, classified_by='user' WHERE id=?", (classification, answer_id))
        q = conn.execute("SELECT * FROM questions WHERE id=?", (a["question_id"],)).fetchone()
        if a["version"] == latest:
            _index_answer(conn, project_id, a["stage_id"], q, answer_id, a["answer_text"], classification, a["version"])
        emit(conn, project_id, "AnswerClassified", "answer", answer_id, {"from": a["classification"], "to": classification}, actor="user")
        state.rebuild(conn, project_id)
    return {"answer_id": answer_id, "classification": classification}


def skip_question(conn, project_id: str, question_id: str, user_id: str) -> dict:
    with tx(conn):
        q = conn.execute("SELECT * FROM questions WHERE id=? AND project_id=?", (question_id, project_id)).fetchone()
        if not q:
            raise not_found("السؤال")
        if q["status"] != "pending":
            raise conflict("not_pending", "السؤال ليس معلقًا")
        conn.execute("UPDATE questions SET status='skipped', updated_at=? WHERE id=?", (now(), question_id))
        emit(conn, project_id, "QuestionSkipped", "question", question_id, {}, actor="user")
        state.rebuild(conn, project_id)
    return {"question_id": question_id, "status": "skipped"}


def list_messages(conn, project_id: str, stage_key: str) -> list[dict]:
    st = docs.stage_row(conn, project_id, stage_key)
    msgs = rows(conn.execute("SELECT m.*, r.status AS run_status, r.request_status, r.response_status, r.error_code FROM messages m "
                             "LEFT JOIN agent_runs r ON r.id=m.agent_run_id WHERE m.stage_id=? ORDER BY m.sequence_number", (st["id"],)))
    for m in msgs:
        m["meta"] = jload(m["meta"], {})
    return msgs


def list_questions(conn, project_id: str, stage_key: str | None = None) -> list[dict]:
    sql = ("SELECT q.*, s.stage_key FROM questions q JOIN stages s ON s.id=q.stage_id WHERE q.project_id=?")
    args = [project_id]
    if stage_key:
        sql += " AND s.stage_key=?"
        args.append(stage_key)
    out = []
    for q in rows(conn.execute(sql + " ORDER BY q.created_at, q.ordinal", args)):
        q["answers"] = rows(conn.execute("SELECT id,answer_text,classification,classified_by,version,created_at,message_id FROM answers WHERE question_id=? ORDER BY version DESC", (q["id"],)))
        q["current_answer"] = q["answers"][0] if q["answers"] else None
        out.append(q)
    return out
