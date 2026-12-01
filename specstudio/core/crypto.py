"""AES-256-GCM envelope for provider secrets.

The master key is never stored in the database, export ZIP, or browser. It is
provided by SPECSTUDIO_MASTER_KEY or kept in a private local key file.
"""
from __future__ import annotations

import base64
import hashlib
import os
import secrets
import stat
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
    def _read_key_file(path: Path) -> bytes:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise SecretStoreError("master key path must be a regular file")
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            encoded = os.read(fd, 129)
        finally:
            os.close(fd)

        if len(encoded) > 128:
            raise SecretStoreError("master key file has an invalid size")
        try:
            key = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as exc:
            raise SecretStoreError("master key file is not valid base64") from exc
        if len(key) != 32:
            raise SecretStoreError("master key file must contain exactly 32 bytes")
        return key

    @staticmethod
    def _create_key_file(path: Path) -> None:
        directory = path.parent
        temporary = directory / f".master-key-{secrets.token_hex(12)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(temporary, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(base64.b64encode(secrets.token_bytes(32)))
                stream.flush()
                os.fsync(stream.fileno())
            try:
                # Publish only a fully written file. A concurrent first-start
                # process may win this link; it will publish its own complete key.
                os.link(temporary, path, follow_symlinks=False)
            except FileExistsError:
                pass
            if os.name == "posix":
                dir_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    @staticmethod
    def load(master_key_b64: str | None, secrets_dir: Path) -> "SecretBox":
        if master_key_b64:
            try:
                return SecretBox(base64.b64decode(master_key_b64, validate=True))
            except Exception as exc:  # noqa: BLE001 — never echo key material
                raise SecretStoreError("SPECSTUDIO_MASTER_KEY is not valid base64 of 32 bytes") from exc

        try:
            secrets_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            if secrets_dir.is_symlink() or not stat.S_ISDIR(secrets_dir.lstat().st_mode):
                raise SecretStoreError("secrets directory must be a real directory")
            if os.name == "posix":
                os.chmod(secrets_dir, 0o700)

            path = secrets_dir / "master.key"
            try:
                SecretBox._read_key_file(path)
            except FileNotFoundError:
                SecretBox._create_key_file(path)
            return SecretBox(SecretBox._read_key_file(path))
        except SecretStoreError:
            raise
        except OSError as exc:
            raise SecretStoreError("master key file is unavailable or insecure") from exc

    def encrypt(self, plaintext: str, aad: str) -> tuple[bytes, bytes]:
        nonce = secrets.token_bytes(12)
        return self._aes.encrypt(nonce, plaintext.encode("utf-8"), aad.encode()), nonce

    def decrypt(self, ciphertext: bytes, nonce: bytes, aad: str) -> str:
        try:
            return self._aes.decrypt(nonce, ciphertext, aad.encode()).decode("utf-8")
        except InvalidTag as exc:
            raise SecretStoreError("stored secret cannot be decrypted with the current master key") from exc
