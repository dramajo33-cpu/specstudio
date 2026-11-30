"""Runtime configuration (environment driven; nothing secret is stored here)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_VERSION = 1


def _flag(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    vendor_dir: Path
    static_dir: Path
    ai_default_provider: str
    ai_default_model: str
    edenai_base_url: str
    sync_runs: bool
    allow_registration: bool
    secure_cookies: bool
    session_ttl_hours: int
    max_import_bytes: int
    master_key_b64: str | None
    context_char_budget: int
    ai_timeout_s: int
    skill_pack: str | None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "specstudio.db"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def secrets_dir(self) -> Path:
        return self.data_dir / "secrets"

    @property
    def eden_base_url(self) -> str:
        """Deprecated compatibility alias for integrations using the old settings field."""
        return self.edenai_base_url

    @property
    def eden_default_model(self) -> str:
        """Deprecated compatibility alias for integrations using the old settings field."""
        return self.ai_default_model

    @staticmethod
    def from_env(**overrides) -> "Settings":
        env = os.environ
        s = Settings(
            data_dir=Path(env.get("SPECSTUDIO_DATA", str(ROOT / "data"))).resolve(),
            vendor_dir=Path(env.get("SPECSTUDIO_VENDOR", str(ROOT / "vendor" / "agent-skills"))).resolve(),
            static_dir=ROOT / "static",
            # Generic default selection; legacy Eden variables remain supported.
            ai_default_provider=env.get("SPECSTUDIO_AI_PROVIDER", "edenai").strip().lower(),
            ai_default_model=env.get("SPECSTUDIO_AI_MODEL", env.get("SPECSTUDIO_EDEN_MODEL", "openai/gpt-latest")),
            # This URL configures only the built-in Eden adapter; arbitrary user URLs are not accepted.
            edenai_base_url=env.get(
                "SPECSTUDIO_PROVIDER_EDENAI_BASE_URL",
                env.get("SPECSTUDIO_EDEN_BASE_URL", "https://api.edenai.run/v3"),
            ).rstrip("/"),
            sync_runs=_flag("SPECSTUDIO_SYNC_RUNS", False),
            allow_registration=_flag("SPECSTUDIO_ALLOW_REGISTRATION", False),
            secure_cookies=_flag("SPECSTUDIO_SECURE_COOKIES", False),
            session_ttl_hours=int(env.get("SPECSTUDIO_SESSION_HOURS", "168")),
            max_import_bytes=int(env.get("SPECSTUDIO_MAX_IMPORT_BYTES", str(25 * 1024 * 1024))),
            master_key_b64=env.get("SPECSTUDIO_MASTER_KEY"),
            context_char_budget=int(env.get("SPECSTUDIO_CONTEXT_CHARS", "60000")),
            ai_timeout_s=int(env.get("SPECSTUDIO_AI_TIMEOUT", "180")),
            skill_pack=env.get("SPECSTUDIO_SKILL_PACK"),
        )
        if overrides:
            from dataclasses import replace
            s = replace(s, **overrides)
        return s
