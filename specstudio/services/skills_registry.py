"""Skill pack registry: discovery, integrity verification, versioned registration.

Skill files are untrusted DATA. They are read as text, re-hashed against pack.lock.json on
every load, and scripts are never executed (not even loadable by the engine).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ..core.util import jdump, jload, new_id, now


class SkillIntegrityError(RuntimeError):
    pass


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def aggregate_checksum(files: list[dict]) -> str:
    lines = [f"{f['path']}\0{f['sha256']}" for f in sorted(files, key=lambda f: f["path"])]
    return _sha("\n".join(lines).encode())


@dataclass
class Pack:
    name: str
    dir: Path
    lock: dict

    @property
    def version(self) -> str:
        return self.lock["packVersion"]


def read_verified(pack: Pack, skill_id: str, rel: str, allow_script: bool = False) -> str:
    skill = pack.lock["skills"].get(skill_id)
    if not skill:
        raise SkillIntegrityError(f"unknown skill {skill_id}")
    entry = next((f for f in skill["files"] if f["path"] == rel), None)
    if entry is None:
        raise SkillIntegrityError(f"{rel} is not part of the locked skill {skill_id}")
    if entry["role"] == "script" and not allow_script:
        raise SkillIntegrityError("scripts are inert data and are never loaded into agent context")
    base = (pack.dir / "skills" / skill_id).resolve()
    path = (base / rel).resolve()
    if base not in path.parents:
        raise SkillIntegrityError("path escapes the skill directory")
    if path.is_symlink() or not path.is_file():
        raise SkillIntegrityError(f"{rel} missing")
    data = path.read_bytes()
    if len(data) != entry["size"] or _sha(data) != entry["sha256"]:
        raise SkillIntegrityError(f"{skill_id}/{rel} does not match the pinned checksum (modified?)")
    return data.decode("utf-8")


def verify_skill(pack: Pack, skill_id: str) -> dict:
    skill = pack.lock["skills"][skill_id]
    problems, files = [], []
    for f in skill["files"]:
        try:
            read_verified(pack, skill_id, f["path"], allow_script=True)
            files.append({"path": f["path"], "role": f["role"], "sha256": f["sha256"], "size": f["size"], "ok": True})
        except SkillIntegrityError as e:
            problems.append(str(e))
            files.append({"path": f["path"], "role": f["role"], "sha256": f["sha256"], "size": f["size"], "ok": False})
    agg_ok = aggregate_checksum(skill["files"]) == skill["checksum"]
    if not agg_ok:
        problems.append("aggregate checksum does not match the lock file")
    return {"skill_id": skill_id, "ok": not problems and agg_ok, "problems": problems, "files": files}


class SkillRegistry:
    def __init__(self, vendor_dir: Path, preferred: str | None = None):
        self.packs: dict[str, Pack] = {}
        for lock in sorted(Path(vendor_dir).glob("*/*/pack.lock.json")) + sorted(Path(vendor_dir).glob("*/pack.lock.json")):
            try:
                data = json.loads(lock.read_text(encoding="utf-8"))
                self.packs[data["packVersion"]] = Pack(lock.parent.name, lock.parent, data)
            except (ValueError, KeyError):
                continue
        if not self.packs:
            raise RuntimeError(f"no skill pack found under {vendor_dir}; run tools/import_skills.py")
        self.active_version = preferred if preferred in self.packs else sorted(self.packs)[-1]

    @property
    def active(self) -> Pack:
        return self.packs[self.active_version]

    def sync(self, conn: sqlite3.Connection) -> None:
        """Register every skill of every pack as an immutable skill_versions row and refresh availability."""
        for pack in self.packs.values():
            for skill_id, sk in pack.lock["skills"].items():
                rep = verify_skill(pack, skill_id)
                row = conn.execute("SELECT id, checksum FROM skill_versions WHERE skill_id=? AND version=?",
                                   (skill_id, pack.version)).fetchone()
                avail = "available" if rep["ok"] else "unavailable"
                if row is None:
                    manifest = {k: sk[k] for k in ("skillId", "description", "entrypoint", "files", "dependencies",
                                                   "externalSkillMentions", "inPackSkillMentions", "projectConventionMentions")}
                    manifest["licenseSha256"] = pack.lock.get("licenseSha256")
                    conn.execute(
                        "INSERT INTO skill_versions(id,skill_id,version,pack_version,source_repository,source_commit,source_path,"
                        "license,imported_at,manifest,checksum,availability) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (new_id(), skill_id, pack.version, pack.version, pack.lock["sourceRepository"], pack.lock["sourceCommit"],
                         sk["sourcePath"], pack.lock["license"], pack.lock["importedAt"], jdump(manifest), sk["checksum"], avail))
                else:
                    if row["checksum"] != sk["checksum"]:
                        avail = "unavailable"        # same version id, different content: refuse to use it
                    conn.execute("UPDATE skill_versions SET availability=? WHERE id=?", (avail, row["id"]))

    def version_id(self, conn: sqlite3.Connection, skill_id: str, pack: Pack | None = None) -> str:
        pack = pack or self.active
        row = conn.execute("SELECT id FROM skill_versions WHERE skill_id=? AND version=?", (skill_id, pack.version)).fetchone()
        if not row:
            raise SkillIntegrityError(f"skill {skill_id}@{pack.version} is not registered")
        return row["id"]

    def pack_for_version(self, conn: sqlite3.Connection, skill_version_id: str) -> tuple[Pack, str]:
        row = conn.execute("SELECT skill_id, version, availability FROM skill_versions WHERE id=?", (skill_version_id,)).fetchone()
        if not row:
            raise SkillIntegrityError("unknown skill version")
        pack = self.packs.get(row["version"])
        if pack is None:
            raise SkillIntegrityError(f"skill pack {row['version']} (used by this project) is not installed")
        if row["availability"] != "available":
            raise SkillIntegrityError(f"skill {row['skill_id']}@{row['version']} failed integrity verification")
        return pack, row["skill_id"]

    # What each operation may load. Scripts are never listed.
    RESOURCE_PLAN = {
        ("idea-refine", "understand_expand"): ["frameworks.md"],
        ("idea-refine", "evaluate_converge"): ["refinement-criteria.md"],
        ("idea-refine", "sharpen_ship"): [],
        ("planning-and-task-breakdown", "*"): ["references/shared/definition-of-done.md"],
    }

    def load_for_operation(self, conn: sqlite3.Connection, skill_version_id: str, phase: str = "*") -> dict:
        pack, skill_id = self.pack_for_version(conn, skill_version_id)
        sk = pack.lock["skills"][skill_id]
        loaded = {"SKILL.md": read_verified(pack, skill_id, sk["entrypoint"])}
        wanted = self.RESOURCE_PLAN.get((skill_id, phase)) or self.RESOURCE_PLAN.get((skill_id, "*")) or []
        for rel in wanted:
            loaded[rel] = read_verified(pack, skill_id, rel)
        return {"skill_id": skill_id, "version": pack.version, "files": loaded,
                "checksums": {f["path"]: f["sha256"] for f in sk["files"] if f["path"] in loaded}}
