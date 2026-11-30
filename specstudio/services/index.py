"""Context Index: every remembered item with kind, source, stage, approval state and version."""
from __future__ import annotations

import re
import sqlite3

from ..core.util import new_id, now


def upsert(conn: sqlite3.Connection, project_id: str, item_kind: str, source_type: str, source_id: str, version: int,
           title: str, body: str, stage_id: str | None = None, question_id: str | None = None,
           document_id: str | None = None, approval_state: str = "none") -> None:
    conn.execute("UPDATE context_index SET is_current=0 WHERE project_id=? AND source_type=? AND source_id=? AND version<>?",
                 (project_id, source_type, source_id, version))
    conn.execute(
        "INSERT INTO context_index(id,project_id,item_kind,source_type,source_id,stage_id,question_id,document_id,approval_state,"
        "version,is_current,title,body,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,1,?,?,?) "
        "ON CONFLICT(project_id,source_type,source_id,version) DO UPDATE SET item_kind=excluded.item_kind,"
        "approval_state=excluded.approval_state,title=excluded.title,body=excluded.body,is_current=1",
        (new_id(), project_id, item_kind, source_type, source_id, stage_id, question_id, document_id, approval_state,
         version, title[:300], body, now()))


def set_approval(conn: sqlite3.Connection, project_id: str, source_type: str, source_id: str, version: int, state: str,
                 item_kind: str | None = None) -> None:
    if item_kind:
        conn.execute("UPDATE context_index SET approval_state=?, item_kind=? WHERE project_id=? AND source_type=? AND source_id=? AND version=?",
                     (state, item_kind, project_id, source_type, source_id, version))
    else:
        conn.execute("UPDATE context_index SET approval_state=? WHERE project_id=? AND source_type=? AND source_id=? AND version=?",
                     (state, project_id, source_type, source_id, version))


def search(conn: sqlite3.Connection, project_id: str, query: str, limit: int = 20) -> list[dict]:
    toks = [t for t in re.findall(r"\w+", query, flags=re.UNICODE) if len(t) > 1][:8]
    if not toks:
        return []
    match = " OR ".join(f'"{t}"' for t in toks)
    cur = conn.execute(
        "SELECT c.id,c.item_kind,c.source_type,c.source_id,c.stage_id,c.approval_state,c.version,c.title,"
        "snippet(context_fts,1,'«','»','…',12) AS snippet FROM context_fts JOIN context_index c ON c.rowid=context_fts.rowid "
        "WHERE context_fts MATCH ? AND c.project_id=? AND c.is_current=1 ORDER BY rank LIMIT ?", (match, project_id, limit))
    return [dict(r) for r in cur.fetchall()]
