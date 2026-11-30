"""Provider key management. The ONLY module that decrypts the API key. Nothing here returns it to a caller other than
AIProviderAdapter, and nothing logs it."""
from __future__ import annotations

import re
import sqlite3

from ..core.crypto import SecretBox, SecretStoreError
from ..core.errors import ApiError, bad
from ..core.util import now, sha256_hex
from ..db.conn import tx
from .provider import AIProvider, ChatRequest, ChatResult, ProviderError

MODEL_RE = re.compile(r"^[A-Za-z0-9_.\-~/:]{1,100}$")
PROVIDER = "edenai"


def _hint(key: str) -> str:
    return "••••" + key[-4:] if len(key) >= 12 else "••••"


class ProviderSettings:
    def __init__(self, box: SecretBox, provider: AIProvider, default_model: str):
        self._box, self._provider, self.default_model = box, provider, default_model

    # ----------------------------------------------------------- read (safe view)
    def view(self, conn: sqlite3.Connection, user_id: str) -> dict:
        r = conn.execute("SELECT * FROM ai_provider_settings WHERE user_id=? AND provider=?", (user_id, PROVIDER)).fetchone()
        if not r:
            return {"provider": "Eden AI", "status": "not_configured", "model": self.default_model, "key_hint": None, "has_key": False,
                    "last_test_at": None, "last_success_at": None, "last_attempt_at": None, "last_attempt_status": None, "ready": False}
        d = dict(r)
        return {"provider": "Eden AI", "status": d["status"], "model": d["model"], "key_hint": d["key_hint"], "has_key": d["ciphertext"] is not None,
                "last_test_at": d["last_test_at"], "last_success_at": d["last_success_at"], "last_attempt_at": d["last_attempt_at"],
                "last_attempt_status": d["last_attempt_status"], "last_error_code": d["last_error_code"],
                "ready": self.is_ready(conn, user_id)}

    def is_ready(self, conn, user_id) -> bool:
        r = conn.execute("SELECT ciphertext,last_success_at,status FROM ai_provider_settings WHERE user_id=? AND provider=?", (user_id, PROVIDER)).fetchone()
        return bool(r and r["ciphertext"] is not None and r["last_success_at"] and r["status"] != "invalid_api_key")

    def require_ready(self, conn, user_id) -> None:
        if not self.is_ready(conn, user_id):
            raise ApiError(409, "ai_not_ready", "لم يتم إعداد مفتاح Eden AI والتحقق من نجاح المصادقة بعد (صفحة إعدادات الذكاء الاصطناعي)")

    # ---------------------------------------------------------------- mutations
    def _validate_key(self, key: str) -> str:
        key = (key or "").strip()
        if not 8 <= len(key) <= 2048 or re.search(r"\s", key) or not key.isprintable():
            raise bad("key_format", "صيغة المفتاح غير صالحة")
        return key

    def _validate_model(self, model: str | None) -> str:
        model = (model or self.default_model).strip()
        if not MODEL_RE.match(model):
            raise bad("model_invalid", "اسم النموذج غير صالح (مثال: openai/gpt-latest)")
        return model

    def _try(self, key: str, model: str) -> tuple[str, str | None]:
        try:
            self._provider.test(key, model)
            return "connected", None
        except ProviderError as e:
            return e.code, (e.detail if e.code == "provider_error" and e.detail in ("insufficient_credits",) else e.code)

    def save_key(self, conn, user_id: str, api_key: str, model: str | None) -> dict:
        """Validate with the provider FIRST. The key is stored (encrypted) only after authentication succeeds."""
        key = self._validate_key(api_key)
        model = self._validate_model(model)
        status, err = self._try(key, model)          # network call happens outside any DB transaction
        ts = now()
        if status != "connected":
            with tx(conn):
                self._ensure_row(conn, user_id, model)
                conn.execute("UPDATE ai_provider_settings SET last_attempt_at=?, last_attempt_status=?, last_attempt_error_code=?, updated_at=? WHERE user_id=? AND provider=?",
                             (ts, status, err, ts, user_id, PROVIDER))
            return {**self.view(conn, user_id), "saved": False, "test_result": status}
        ct, nonce = self._box.encrypt(key, aad=f"{user_id}|{PROVIDER}")
        with tx(conn):
            self._ensure_row(conn, user_id, model)
            conn.execute(
                "UPDATE ai_provider_settings SET model=?, ciphertext=?, nonce=?, key_id=?, key_hint=?, fingerprint=?, status='connected', last_test_at=?, last_success_at=?, "
                "last_error_code=NULL, last_attempt_at=?, last_attempt_status='connected', last_attempt_error_code=NULL, updated_at=? WHERE user_id=? AND provider=?",
                (model, ct, nonce, self._box.key_id, _hint(key), sha256_hex("fp:" + key)[:12], ts, ts, ts, ts, user_id, PROVIDER))
        return {**self.view(conn, user_id), "saved": True, "test_result": "connected"}

    def test_stored(self, conn, user_id: str) -> dict:
        key = self._secret(conn, user_id)
        if key is None:
            return {**self.view(conn, user_id), "test_result": "not_configured"}
        model = conn.execute("SELECT model FROM ai_provider_settings WHERE user_id=? AND provider=?", (user_id, PROVIDER)).fetchone()["model"]
        status, err = self._try(key, model)
        self._record(conn, user_id, status, err, tested=True)
        return {**self.view(conn, user_id), "test_result": status}

    def update_model(self, conn, user_id: str, model: str) -> dict:
        model = self._validate_model(model)
        with tx(conn):
            self._ensure_row(conn, user_id, model)
            conn.execute("UPDATE ai_provider_settings SET model=?, updated_at=? WHERE user_id=? AND provider=?", (model, now(), user_id, PROVIDER))
        return self.view(conn, user_id)

    def remove_key(self, conn, user_id: str) -> dict:
        with tx(conn):
            conn.execute("UPDATE ai_provider_settings SET ciphertext=NULL, nonce=NULL, key_id=NULL, key_hint=NULL, fingerprint=NULL, status='not_configured', "
                         "last_success_at=NULL, last_error_code=NULL, updated_at=? WHERE user_id=? AND provider=?", (now(), user_id, PROVIDER))
        return self.view(conn, user_id)

    def _ensure_row(self, conn, user_id, model):
        t = now()
        conn.execute("INSERT OR IGNORE INTO ai_provider_settings(user_id,provider,model,status,created_at,updated_at) VALUES (?,?,?,'not_configured',?,?)", (user_id, PROVIDER, model, t, t))

    def _record(self, conn, user_id, status, err, tested=False):
        ts = now()
        with tx(conn):
            if status == "connected":
                conn.execute("UPDATE ai_provider_settings SET status='connected', last_test_at=COALESCE(?,last_test_at), last_success_at=?, last_error_code=NULL, last_attempt_at=?, "
                             "last_attempt_status='connected', last_attempt_error_code=NULL, updated_at=? WHERE user_id=? AND provider=?",
                             (ts if tested else None, ts, ts, ts, user_id, PROVIDER))
            else:
                # Only a rejected key flips the stored status to invalid; transient errors never lock the user out.
                new_status = "invalid_api_key" if status == "invalid_api_key" else None
                conn.execute("UPDATE ai_provider_settings SET status=COALESCE(?,CASE WHEN ? THEN ? ELSE status END), last_test_at=COALESCE(?,last_test_at), last_error_code=?, "
                             "last_attempt_at=?, last_attempt_status=?, last_attempt_error_code=?, updated_at=? WHERE user_id=? AND provider=?",
                             (new_status, 1 if tested else 0, status, ts if tested else None, err, ts, status, err, ts, user_id, PROVIDER))

    # ------------------------------------------------------------- secret access
    def _secret(self, conn, user_id: str) -> str | None:
        r = conn.execute("SELECT ciphertext,nonce FROM ai_provider_settings WHERE user_id=? AND provider=?", (user_id, PROVIDER)).fetchone()
        if not r or r["ciphertext"] is None:
            return None
        try:
            return self._box.decrypt(bytes(r["ciphertext"]), bytes(r["nonce"]), aad=f"{user_id}|{PROVIDER}")
        except SecretStoreError as e:
            raise ApiError(500, "secret_unreadable", "تعذّر فك تشفير المفتاح المحفوظ (تغيّر مفتاح التشفير الرئيسي). أعد إدخال مفتاح Eden AI") from e


class AIProviderAdapter:
    """What the Skills Engine talks to. It resolves the user's key internally; callers only ever see ChatResult/ProviderError."""

    def __init__(self, settings: ProviderSettings, provider: AIProvider, timeout: int):
        self._s, self._p, self._timeout = settings, provider, timeout

    def model_for(self, conn, user_id: str) -> str:
        r = conn.execute("SELECT model FROM ai_provider_settings WHERE user_id=? AND provider=?", (user_id, PROVIDER)).fetchone()
        return r["model"] if r else self._s.default_model

    def complete(self, conn, user_id: str, messages: list[dict], max_tokens: int = 8000, temperature: float = 0.4) -> ChatResult:
        key = self._s._secret(conn, user_id)
        if key is None:
            raise ProviderError("invalid_api_key", "لا يوجد مفتاح محفوظ")
        model = self.model_for(conn, user_id)
        try:
            res = self._p.chat(key, ChatRequest(messages, model, max_tokens, temperature), self._timeout)
        except ProviderError as e:
            self._s._record(conn, user_id, e.code, e.detail if e.code == "provider_error" else e.code)
            raise
        self._s._record(conn, user_id, "connected", None)
        return res
