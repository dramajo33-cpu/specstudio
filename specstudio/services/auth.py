"""Local accounts + server-side sessions. Passwords: scrypt. Session tokens: random, stored only as SHA-256."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from ..core.errors import ApiError, bad, conflict
from ..core.util import new_id, now, sha256_hex
from ..db.conn import tx

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{3,64}$")
_N, _R, _P = 2 ** 14, 8, 1
_fail: dict[str, list[float]] = {}
_lock = threading.Lock()


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:  # noqa: BLE001
        return False


def _throttle_check(key: str):
    with _lock:
        ts = [t for t in _fail.get(key, []) if time.time() - t < 300]
        _fail[key] = ts
        if len(ts) >= 8:
            raise ApiError(429, "too_many_attempts", "محاولات دخول كثيرة؛ حاول بعد بضع دقائق")


def _throttle_fail(key: str):
    with _lock:
        _fail.setdefault(key, []).append(time.time())


def reset_throttle():
    with _lock:
        _fail.clear()


def user_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def register(conn, username: str, password: str, display_name: str, allow_registration: bool) -> dict:
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise bad("username_invalid", "اسم المستخدم: 3-64 حرفًا إنجليزيًا أو أرقامًا أو . _ -")
    if not isinstance(password, str) or len(password) < 10 or len(password) > 200:
        raise bad("password_weak", "كلمة المرور يجب ألا تقل عن 10 أحرف")
    h = hash_password(password)       # CPU-heavy work outside the transaction
    with tx(conn):
        first = user_count(conn) == 0
        if not first and not allow_registration:
            raise ApiError(403, "registration_closed", "التسجيل مغلق. اطلب من مدير النظام تفعيله")
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise conflict("username_taken", "اسم المستخدم مستخدم")
        uid = new_id()
        conn.execute("INSERT INTO users(id,username,display_name,password_hash,is_active,created_at) VALUES (?,?,?,?,1,?)",
                     (uid, username, (display_name or username)[:100], h, now()))
    return {"id": uid, "username": username, "display_name": display_name or username}


def login(conn, username: str, password: str, ttl_hours: int, ip: str = "") -> tuple[dict, str, str]:
    key = f"{(username or '').lower()}|{ip}"
    _throttle_check(key)
    u = conn.execute("SELECT * FROM users WHERE username=? AND is_active=1", (username or "",)).fetchone()
    ok = verify_password(password or "", u["password_hash"]) if u else verify_password(password or "", hash_password("x" * 12))
    if not u or not ok:
        _throttle_fail(key)
        raise ApiError(401, "bad_credentials", "اسم المستخدم أو كلمة المرور غير صحيحة")
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    exp = (datetime.now(timezone.utc) + timedelta(hours=ttl_hours)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    with tx(conn):
        conn.execute("INSERT INTO sessions(id,user_id,token_hash,csrf_token,created_at,expires_at,last_seen_at) VALUES (?,?,?,?,?,?,?)",
                     (new_id(), u["id"], sha256_hex(token), csrf, now(), exp, now()))
        conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (now(), u["id"]))
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))
    return {"id": u["id"], "username": u["username"], "display_name": u["display_name"]}, token, csrf


def resolve(conn, token: str | None) -> tuple[dict, dict] | None:
    if not token:
        return None
    s = conn.execute("SELECT s.*, u.username, u.display_name, u.is_active FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=?", (sha256_hex(token),)).fetchone()
    if not s or not s["is_active"] or s["expires_at"] < now():
        return None
    return ({"id": s["user_id"], "username": s["username"], "display_name": s["display_name"]}, {"id": s["id"], "csrf": s["csrf_token"]})


def logout(conn, token: str | None) -> None:
    if token:
        with tx(conn):
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (sha256_hex(token),))
