"""AES-256-GCM envelope for provider secrets.

The master key is NEVER stored in the database, the export ZIP or the browser.
It comes from SPECSTUDIO_MASTER_KEY (base64, 32 bytes) or, on first run, from a
0600 key file under data/secrets/. In production inject it from a secret manager.
"""
from __future__ import annotations

import base64
import hashlib
import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class SecretStoreError(RuntimeError):
    pass


class SecretBox:
    def __init__(self, key: bytes):
        if len(key) != 32:
            raise SecretStoreError("master key must be exactly 32 bytes")
        self._aes = AESGCM(key)
        self.key_id = hashlib.sha256(b"specstudio-key-id:" + key).hexdigest()[:16]

    @staticmethod
    def load(master_key_b64: str | None, secrets_dir: Path) -> "SecretBox":
        if master_key_b64:
            try:
                return SecretBox(base64.b64decode(master_key_b64, validate=True))
            except Exception as e:  # noqa: BLE001 - never echo the key material
                raise SecretStoreError("SPECSTUDIO_MASTER_KEY is not valid base64 of 32 bytes") from e
        secrets_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(secrets_dir, 0o700)
        path = secrets_dir / "master.key"
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(base64.b64encode(secrets.token_bytes(32)))
        return SecretBox(base64.b64decode(path.read_bytes()))

    def encrypt(self, plaintext: str, aad: str) -> tuple[bytes, bytes]:
        nonce = secrets.token_bytes(12)
        return self._aes.encrypt(nonce, plaintext.encode("utf-8"), aad.encode()), nonce

    def decrypt(self, ciphertext: bytes, nonce: bytes, aad: str) -> str:
        try:
            return self._aes.decrypt(nonce, ciphertext, aad.encode()).decode("utf-8")
        except InvalidTag as e:
            raise SecretStoreError("stored secret cannot be decrypted with the current master key") from e
