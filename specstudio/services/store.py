"""Immutable document-version file store (server side). Content is addressed by DB rows + checksums."""
from __future__ import annotations

import os
from pathlib import Path

from ..core.util import sha256_hex


class StoreError(RuntimeError):
    pass


class FileStore:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _safe(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if self.root not in p.parents:
            raise StoreError("path escapes the file store")
        return p

    def init_project(self, project_id: str) -> None:
        self._safe(project_id).mkdir(parents=True, exist_ok=True)

    def write_version(self, project_id: str, document_id: str, version_number: int, content: str) -> tuple[str, str, int]:
        rel = f"{project_id}/{document_id}/v{version_number:04d}.md"
        p = self._safe(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)      # never overwrite a version
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        return rel, sha256_hex(data), len(data)

    def write_blob(self, project_id: str, name: str, content: str) -> str:
        rel = f"{project_id}/_runs/{name}"
        p = self._safe(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return rel

    def read(self, rel: str, checksum: str | None = None) -> str:
        p = self._safe(rel)
        if not p.is_file():
            raise StoreError("stored file is missing")
        data = p.read_bytes()
        if checksum and sha256_hex(data) != checksum:
            raise StoreError("stored file failed its checksum (tampered or corrupted)")
        return data.decode("utf-8")
