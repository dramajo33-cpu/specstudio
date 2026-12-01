"""Provider-neutral API-key storage and the only secret boundary for AI calls.

The Skills Engine receives ChatResult/ProviderError only. Provider selection, key
decryption, status recording and adapter resolution remain inside this module.
"""
from __future__ import annotations

import re
import sqlite3

from ..core.crypto import SecretBox, SecretStoreError
from ..core.errors import ApiError, bad
from ..core.util import now, sha256_hex
from ..db.conn import tx
from .provider import ChatRequest, ChatResult, ProviderError
from .openai_compatible import OpenAICompatibleProvider, normalize_base_url
from .registry import ProviderRegistry

MODEL_RE = re.compile(r"^[A-Za-z0-9_.\-~/:]{1,200}$")
PROVIDER = "edenai"  # Backward-compatibility identifier for existing installations.


def _hint(key: str) -> str:
    # Do not expose even a suffix of a provider credential in API responses.
    return "••••"


class ProviderSettings:
    def __init__(self, box: SecretBox, registry: ProviderRegistry, default_provider_id: str, default_model: str):
        if not registry.contains(default_provider_id):
            raise ValueError(f"Default AI provider '{default_provider_id}' is not registered.")
        self._box = box
        self._registry = registry
        self.default_provider_id = default_provider_id
        self.default_model = default_model

    def active_provider_id(self, conn: sqlite3.Connection, user_id: str) -> str:
        row = conn.execute(
            "SELECT active_provider_id FROM ai_provider_preferences WHERE user_id=?",
            (user_id,),
        ).fetchone()
        provider_id = row["active_provider_id"] if row else self.default_provider_id
        if not self._registry.contains(provider_id):
            raise ApiError(503, "provider_unavailable", "المزوّد المحدد غير مثبّت في هذا الإصدار.")
        return provider_id

    def _provider_id(self, conn, user_id: str, provider_id: str | None = None) -> str:
        selected = (provider_id or self.active_provider_id(conn, user_id)).strip().lower()
        if not selected or not self._registry.contains(selected):
            raise bad("provider_unavailable", "مزوّد الذكاء الاصطناعي غير متاح في هذا الإصدار.")
        return selected

    def select_provider(self, conn: sqlite3.Connection, user_id: str, provider_id: str) -> dict:
        provider_id = self._provider_id(conn, user_id, provider_id)
        with tx(conn):
            conn.execute(
                "INSERT INTO ai_provider_preferences(user_id,active_provider_id,updated_at) VALUES (?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET active_provider_id=excluded.active_provider_id, updated_at=excluded.updated_at",
                (user_id, provider_id, now()),
            )
        return self.view(conn, user_id, provider_id)

    def providers_view(self, conn: sqlite3.Connection, user_id: str) -> list[dict]:
        active = self.active_provider_id(conn, user_id)
        output = []
        for item in self._registry.list():
            row = conn.execute(
                "SELECT model,ciphertext,status,last_success_at FROM ai_provider_settings WHERE user_id=? AND provider=?",
                (user_id, item["id"]),
            ).fetchone()
            has_key = bool(row and row["ciphertext"] is not None)
            ready = bool(has_key and row["last_success_at"] and row["status"] != "invalid_api_key")
            output.append({
                "id": item["id"], "name": item["name"], "active": item["id"] == active,
                "configured": has_key, "ready": ready,
                "model": row["model"] if row else self._default_model_for(item["id"]),
            })
        return output

    def view(self, conn: sqlite3.Connection, user_id: str, provider_id: str | None = None) -> dict:
        provider_id = self._provider_id(conn, user_id, provider_id)
        descriptor = self._registry.describe(provider_id)
        row = conn.execute(
            "SELECT * FROM ai_provider_settings WHERE user_id=? AND provider=?",
            (user_id, provider_id),
        ).fetchone()
        if not row:
            result = {
                "provider": descriptor["name"], "provider_id": provider_id, "provider_name": descriptor["name"],
                "status": "not_configured", "model": self._default_model_for(provider_id),
                "key_hint": None, "has_key": False, "last_test_at": None, "last_success_at": None,
                "last_attempt_at": None, "last_attempt_status": None, "last_error_code": None, "ready": False, "base_url": None,
            }
        else:
            data = dict(row)
            result = {
                "provider": descriptor["name"], "provider_id": provider_id, "provider_name": descriptor["name"],
                "status": data["status"], "model": data["model"], "key_hint": data["key_hint"],
                "has_key": data["ciphertext"] is not None, "last_test_at": data["last_test_at"],
                "last_success_at": data["last_success_at"], "last_attempt_at": data["last_attempt_at"],
                "last_attempt_status": data["last_attempt_status"], "last_error_code": data["last_error_code"],
                "ready": self.is_ready(conn, user_id, provider_id), "base_url": data.get("base_url"),
            }
        result["active_provider"] = self.active_provider_id(conn, user_id)
        result["providers"] = self.providers_view(conn, user_id)
        return result

    def is_ready(self, conn: sqlite3.Connection, user_id: str, provider_id: str | None = None) -> bool:
        provider_id = self._provider_id(conn, user_id, provider_id)
        row = conn.execute(
            "SELECT ciphertext,last_success_at,status FROM ai_provider_settings WHERE user_id=? AND provider=?",
            (user_id, provider_id),
        ).fetchone()
        return bool(row and row["ciphertext"] is not None and row["last_success_at"] and row["status"] != "invalid_api_key")

    def require_ready(self, conn: sqlite3.Connection, user_id: str, provider_id: str | None = None) -> None:
        provider_id = self._provider_id(conn, user_id, provider_id)
        if not self.is_ready(conn, user_id, provider_id):
            name = self._registry.describe(provider_id)["name"]
            raise ApiError(409, "ai_not_ready", f"لم يتم إعداد مفتاح {name} والتحقق من نجاح الاتصال بعد.")

    def _default_model_for(self, provider_id: str) -> str:
        return self.default_model if provider_id == self.default_provider_id else ""

    def _validate_key(self, key: str) -> str:
        if not isinstance(key, str):
            raise bad("key_format", "صيغة المفتاح غير صالحة")
        key = key.strip()
        if not 8 <= len(key) <= 2048 or re.search(r"\s", key) or not key.isprintable():
            raise bad("key_format", "صيغة المفتاح غير صالحة")
        return key

    def _validate_model(self, model: str | None, provider_id: str) -> str:
        if model is not None and not isinstance(model, str):
            raise bad("model_invalid", "اسم النموذج غير صالح.")
        model = (model or self._default_model_for(provider_id)).strip()
        if not model:
            raise bad("model_required", "اسم النموذج مطلوب لهذا المزوّد.")
        if not MODEL_RE.fullmatch(model):
            raise bad("model_invalid", "اسم النموذج غير صالح.")
        return model

    def _provider_for(self, conn: sqlite3.Connection, user_id: str, provider_id: str, base_url: str | None = None):
        if provider_id == OpenAICompatibleProvider.name:
            if base_url is None:
                row = conn.execute(
                    "SELECT base_url FROM ai_provider_settings WHERE user_id=? AND provider=?",
                    (user_id, provider_id),
                ).fetchone()
                base_url = row["base_url"] if row else None
            return OpenAICompatibleProvider(base_url)
        return self._registry.get(provider_id)

    def _try(self, conn: sqlite3.Connection, user_id: str, provider_id: str, key: str,
             model: str, base_url: str | None = None) -> tuple[str, str | None]:
        try:
            self._provider_for(conn, user_id, provider_id, base_url).test(key, model)
            return "connected", None
        except ProviderError as exc:
            detail = exc.detail if exc.code == "provider_error" and exc.detail == "insufficient_credits" else exc.code
            return exc.code, detail

    def save_key(self, conn: sqlite3.Connection, user_id: str, api_key: str, model: str | None,
                 provider_id: str | None = None, base_url: str | None = None) -> dict:
        """Test the new key first. Persist it encrypted only after provider authentication succeeds."""
        provider_id = self._provider_id(conn, user_id, provider_id)
        key = self._validate_key(api_key)
        model = self._validate_model(model, provider_id)
        if provider_id == OpenAICompatibleProvider.name:
            try:
                base_url = normalize_base_url(base_url or "")
            except ProviderError as exc:
                raise bad("base_url_invalid", exc.message) from exc
        elif base_url is not None:
            raise bad("base_url_not_supported", "Base URL مخصص غير مدعوم لهذا المزوّد.")

        status, error_code = self._try(conn, user_id, provider_id, key, model, base_url)
        timestamp = now()
        if status != "connected":
            with tx(conn):
                self._ensure_row(conn, user_id, provider_id, model)
                conn.execute(
                    "UPDATE ai_provider_settings SET last_attempt_at=?,last_attempt_status=?,last_attempt_error_code=?,updated_at=? "
                    "WHERE user_id=? AND provider=?",
                    (timestamp, status, error_code, timestamp, user_id, provider_id),
                )
            return {
                **self.view(conn, user_id, provider_id),
                "saved": False,
                "test_result": status,
            }

        ciphertext, nonce = self._box.encrypt(key, aad=f"{user_id}|{provider_id}")
        with tx(conn):
            self._ensure_row(conn, user_id, provider_id, model)
            conn.execute(
                "UPDATE ai_provider_settings SET model=?,ciphertext=?,nonce=?,key_id=?,key_hint=?,fingerprint=?,status='connected',"
                "last_test_at=?,last_success_at=?,last_error_code=NULL,last_attempt_at=?,last_attempt_status='connected',"
                "last_attempt_error_code=NULL,base_url=COALESCE(?,base_url),updated_at=? WHERE user_id=? AND provider=?",
                (model, ciphertext, nonce, self._box.key_id, _hint(key), sha256_hex("fp:" + key)[:12],
                 timestamp, timestamp, timestamp, base_url, timestamp, user_id, provider_id),
            )
        return {**self.view(conn, user_id, provider_id), "saved": True, "test_result": "connected"}

    def test_stored(self, conn: sqlite3.Connection, user_id: str, provider_id: str | None = None) -> dict:
        provider_id = self._provider_id(conn, user_id, provider_id)
        key = self._secret(conn, user_id, provider_id)
        if key is None:
            return {**self.view(conn, user_id, provider_id), "test_result": "not_configured"}
        row = conn.execute(
            "SELECT model,base_url FROM ai_provider_settings WHERE user_id=? AND provider=?",
            (user_id, provider_id),
        ).fetchone()
        status, error_code = self._try(conn, user_id, provider_id, key, row["model"], row["base_url"])
        self._record(conn, user_id, provider_id, status, error_code, tested=True)
        return {**self.view(conn, user_id, provider_id), "test_result": status}

    def update_model(self, conn: sqlite3.Connection, user_id: str, model: str,
                     provider_id: str | None = None) -> dict:
        """Only adopt a changed model after an authenticated test succeeds."""
        provider_id = self._provider_id(conn, user_id, provider_id)
        model = self._validate_model(model, provider_id)
        row = conn.execute(
            "SELECT ciphertext,model,base_url FROM ai_provider_settings WHERE user_id=? AND provider=?",
            (user_id, provider_id),
        ).fetchone()

        if not row or row["ciphertext"] is None:
            with tx(conn):
                self._ensure_row(conn, user_id, provider_id, model)
                conn.execute(
                    "UPDATE ai_provider_settings SET model=?,status='not_configured',last_success_at=NULL,"
                    "last_error_code=NULL,updated_at=? WHERE user_id=? AND provider=?",
                    (model, now(), user_id, provider_id),
                )
            return {**self.view(conn, user_id, provider_id), "saved": True, "test_result": "not_configured"}

        key = self._secret(conn, user_id, provider_id)
        if key is None:
            raise ApiError(409, "ai_not_ready", "أعد إدخال مفتاح المزوّد قبل تغيير النموذج.")
        status, error_code = self._try(conn, user_id, provider_id, key, model, row["base_url"])
        if status != "connected":
            self._record(conn, user_id, provider_id, status, error_code, tested=True)
            return {**self.view(conn, user_id, provider_id), "saved": False, "test_result": status}

        timestamp = now()
        with tx(conn):
            conn.execute(
                "UPDATE ai_provider_settings SET model=?,status='connected',last_test_at=?,last_success_at=?,"
                "last_error_code=NULL,last_attempt_at=?,last_attempt_status='connected',"
                "last_attempt_error_code=NULL,updated_at=? WHERE user_id=? AND provider=?",
                (model, timestamp, timestamp, timestamp, timestamp, user_id, provider_id),
            )
        return {**self.view(conn, user_id, provider_id), "saved": True, "test_result": "connected"}

    def remove_key(self, conn: sqlite3.Connection, user_id: str, provider_id: str | None = None) -> dict:
        provider_id = self._provider_id(conn, user_id, provider_id)
        with tx(conn):
            conn.execute(
                "UPDATE ai_provider_settings SET ciphertext=NULL,nonce=NULL,key_id=NULL,key_hint=NULL,fingerprint=NULL,"
                "status='not_configured',last_success_at=NULL,last_error_code=NULL,updated_at=? WHERE user_id=? AND provider=?",
                (now(), user_id, provider_id),
            )
        return self.view(conn, user_id, provider_id)

    @staticmethod
    def _ensure_row(conn, user_id: str, provider_id: str, model: str) -> None:
        timestamp = now()
        conn.execute(
            "INSERT OR IGNORE INTO ai_provider_settings(user_id,provider,model,status,created_at,updated_at) "
            "VALUES (?,?,?,'not_configured',?,?)",
            (user_id, provider_id, model, timestamp, timestamp),
        )

    @staticmethod
    def _record(conn, user_id: str, provider_id: str, status: str, error_code: str | None,
                tested: bool = False) -> None:
        timestamp = now()
        with tx(conn):
            if status == "connected":
                conn.execute(
                    "UPDATE ai_provider_settings SET status='connected',last_test_at=COALESCE(?,last_test_at),"
                    "last_success_at=?,last_error_code=NULL,last_attempt_at=?,last_attempt_status='connected',"
                    "last_attempt_error_code=NULL,updated_at=? WHERE user_id=? AND provider=?",
                    (timestamp if tested else None, timestamp, timestamp, timestamp, user_id, provider_id),
                )
            else:
                new_status = "invalid_api_key" if status == "invalid_api_key" else None
                conn.execute(
                    "UPDATE ai_provider_settings SET status=COALESCE(?,CASE WHEN ? THEN ? ELSE status END),"
                    "last_test_at=COALESCE(?,last_test_at),last_error_code=?,last_attempt_at=?,last_attempt_status=?,"
                    "last_attempt_error_code=?,updated_at=? WHERE user_id=? AND provider=?",
                    (new_status, 1 if tested else 0, status, timestamp if tested else None, error_code,
                     timestamp, status, error_code, timestamp, user_id, provider_id),
                )

    def _secret(self, conn: sqlite3.Connection, user_id: str, provider_id: str) -> str | None:
        row = conn.execute(
            "SELECT ciphertext,nonce FROM ai_provider_settings WHERE user_id=? AND provider=?",
            (user_id, provider_id),
        ).fetchone()
        if not row or row["ciphertext"] is None:
            return None
        try:
            return self._box.decrypt(bytes(row["ciphertext"]), bytes(row["nonce"]), aad=f"{user_id}|{provider_id}")
        except SecretStoreError as exc:
            raise ApiError(500, "secret_unreadable", "تعذّر فك تشفير مفتاح المزوّد المحفوظ. أعد إدخال المفتاح.") from exc


class AIProviderAdapter:
    """Stable engine-facing boundary. Provider details and credentials never escape it."""

    def __init__(self, settings: ProviderSettings, timeout: int):
        self._settings = settings
        self._registry = settings._registry
        self._timeout = timeout

    def provider_id_for(self, conn: sqlite3.Connection, user_id: str) -> str:
        """Return the active provider ID so a run can pin its selection at enqueue time."""
        return self._settings.active_provider_id(conn, user_id)

    def require_ready(self, conn: sqlite3.Connection, user_id: str, provider_id: str | None = None) -> None:
        self._settings.require_ready(conn, user_id, provider_id)

    def model_for(self, conn: sqlite3.Connection, user_id: str, provider_id: str | None = None) -> str:
        provider_id = self._settings._provider_id(conn, user_id, provider_id)
        row = conn.execute(
            "SELECT model FROM ai_provider_settings WHERE user_id=? AND provider=?",
            (user_id, provider_id),
        ).fetchone()
        return row["model"] if row else self._settings._default_model_for(provider_id)

    def complete(self, conn: sqlite3.Connection, user_id: str, messages: list[dict],
                 max_tokens: int = 8000, temperature: float = 0.4,
                 provider_id: str | None = None, model: str | None = None) -> ChatResult:
        # A run passes its pinned provider/model. Direct callers may omit them and
        # continue to use the user's currently active provider.
        provider_id = self._settings._provider_id(conn, user_id, provider_id)
        key = self._settings._secret(conn, user_id, provider_id)
        if key is None:
            raise ProviderError("invalid_api_key", "لم يتم حفظ مفتاح للمزوّد المحدد.")
        model = self._settings._validate_model(model, provider_id) if model is not None else self.model_for(conn, user_id, provider_id)
        provider = self._settings._provider_for(conn, user_id, provider_id)
        try:
            result = provider.chat(key, ChatRequest(messages, model, max_tokens, temperature), self._timeout)
        except ProviderError as exc:
            self._settings._record(
                conn, user_id, provider_id, exc.code,
                "insufficient_credits" if exc.code == "provider_error" and exc.detail == "insufficient_credits" else exc.code,
            )
            raise
        self._settings._record(conn, user_id, provider_id, "connected", None)
        return result
