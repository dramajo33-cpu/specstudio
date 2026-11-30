from __future__ import annotations

import sqlite3

from ..core.util import jdump, new_id, now


def emit(conn: sqlite3.Connection, project_id: str, event_type: str, entity_type: str, entity_id: str | None,
         payload: dict | None = None, actor: str = "system") -> int:
    assert conn.in_transaction, "events must be written inside the transaction of the change they describe"
    seq = conn.execute("SELECT COALESCE(MAX(sequence_number),0)+1 FROM project_events WHERE project_id=?", (project_id,)).fetchone()[0]
    conn.execute(
        "INSERT INTO project_events(id,project_id,event_type,entity_type,entity_id,payload,sequence_number,actor,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (new_id(), project_id, event_type, entity_type, entity_id, jdump(payload or {}), seq, actor, now()))
    return seq
