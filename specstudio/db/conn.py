from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from ..core.util import now, sha256_hex

MIGRATIONS = Path(__file__).parent / "migrations"


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection):
    """Atomic unit of work. Re-entrant: an inner call joins the outer transaction."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def migrate(conn: sqlite3.Connection) -> list[str]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations("
        "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL, checksum TEXT NOT NULL)"
    )
    done = {r["version"]: r["checksum"] for r in conn.execute("SELECT * FROM schema_migrations")}
    applied = []
    for f in sorted(MIGRATIONS.glob("*.sql")):
        sql = f.read_text(encoding="utf-8")
        cs = sha256_hex(sql)
        if f.stem in done:
            if done[f.stem] != cs:
                raise RuntimeError(f"migration {f.name} was modified after being applied")
            continue
        conn.executescript("BEGIN IMMEDIATE;\n" + sql + "\n")
        conn.execute("INSERT INTO schema_migrations VALUES (?,?,?)", (f.stem, now(), cs))
        conn.execute("COMMIT")
        applied.append(f.stem)
    return applied
