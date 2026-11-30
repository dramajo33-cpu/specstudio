#!/usr/bin/env python3
"""Import a pinned set of Agent Skills into the studio's vendor directory.

Upstream: https://github.com/addyosmani/agent-skills (MIT).

Safety model
------------
* The source clone is untrusted DATA. Nothing inside it is ever executed.
* Files are read from git's object store (``ls-tree`` / ``cat-file``), not from
  the working tree. Every blob's git object id is recomputed and compared with
  the tree entry, so each copied file is provably byte-identical to the
  upstream commit.
* Symlinks and submodules are rejected.
* Scripts are stored as inert data (mode 0644, ``executable: false``).
* An existing pack directory is never replaced: if the same pack version would
  receive different content, the import fails. Updating means importing a NEW
  pack version (a new directory); old versions stay on disk so projects that
  were produced with them remain reproducible.
* Resource references found inside the skills are resolved against the skill
  folder. A reference that resolves to nothing and is not a known
  "project convention" mention fails the import, so an upgrade can never
  silently miss a newly required resource.

Usage
-----
    python tools/import_skills.py --repo /path/to/agent-skills --commit <sha> \
        --dest vendor/agent-skills
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SKILLS = [
    "interview-me",
    "idea-refine",
    "spec-driven-development",
    "planning-and-task-breakdown",
]

UPSTREAM_REPOSITORY = "https://github.com/addyosmani/agent-skills"
LOCK_NAME = "pack.lock.json"
LOCK_SCHEMA = 1

# Mentions that are conventions of the original coding-agent environment,
# not resources the skill needs in order to run.
CONVENTION_PREFIXES = ("docs/", "tasks/", "spec/")
CONVENTION_NAMES = {
    "CLAUDE.md", "AGENTS.md", "SPEC.md", "README.md",
}
CONVENTION_PATTERNS = [
    re.compile(r"^SPEC-[\w<>\[\]-]+\.md$"),
    re.compile(r"^\.(?:agents|cursor|claude)/"),
]

PATH_TOKEN = re.compile(
    r"(?<![\w/.<>-])"
    r"((?:<skill-dir>/)?(?:[\w.<>\[\]-]+/)*[\w.<>\[\]-]+\.(?:md|sh|py|json|ya?ml|txt))"
    r"(?![\w-])"
)
SKILL_PATH = re.compile(r"^skills/([a-z0-9-]+)/SKILL\.md$")
BACKTICK_NAME = re.compile(r"`(?:skills/)?([a-z][a-z0-9]*(?:-[a-z0-9]+)+)(?:/SKILL\.md)?`")

GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
    "LC_ALL": "C",
}


class ImportError_(SystemExit):
    pass


def fail(msg: str) -> "None":
    raise ImportError_(f"import_skills: {msg}")


def git(repo: str, *args: str) -> bytes:
    proc = subprocess.run(
        ["git", "-C", repo, *args], capture_output=True, env=GIT_ENV, check=False
    )
    if proc.returncode != 0:
        fail(f"git {' '.join(args)} failed: {proc.stderr.decode(errors='replace')[:300]}")
    return proc.stdout


def blob_id(data: bytes, hex_len: int) -> str:
    header = b"blob %d\0" % len(data)
    algo = hashlib.sha1 if hex_len == 40 else hashlib.sha256
    return algo(header + data).hexdigest()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ls_tree(repo: str, commit: str, path: str) -> list[dict]:
    raw = git(repo, "ls-tree", "-r", "-z", "--long", commit, "--", path)
    out = []
    for rec in raw.split(b"\0"):
        if not rec:
            continue
        meta, _, name = rec.partition(b"\t")
        mode, otype, oid, size = meta.decode().split(None, 3)
        out.append(
            {"mode": mode, "type": otype, "oid": oid, "size": int(size) if size.strip() != "-" else 0,
             "path": name.decode("utf-8")}
        )
    return out


def parse_frontmatter(text: str) -> dict:
    """Single-line `key: value` frontmatter (all upstream skills use this form)."""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    meta = {}
    for line in text[3:end].splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()
    return meta


def classify_role(rel: str) -> str:
    if rel == "SKILL.md":
        return "entrypoint"
    if rel.startswith("scripts/"):
        return "script"
    if rel.startswith("references/"):
        return "reference"
    return "resource"


def is_convention(token: str) -> bool:
    if token.startswith(CONVENTION_PREFIXES) or token in CONVENTION_NAMES:
        return True
    return any(p.search(token) for p in CONVENTION_PATTERNS)


def scan_references(skill_id: str, files: dict[str, bytes], all_skill_ids: set[str]) -> dict:
    resolved, conventions, external, unresolved = set(), set(), set(), set()
    for rel, data in files.items():
        if not rel.endswith(".md"):
            continue
        text = data.decode("utf-8", errors="replace")
        for m in BACKTICK_NAME.finditer(text):
            name = m.group(1)
            if name != skill_id and name in all_skill_ids:
                external.add(name)
        for m in PATH_TOKEN.finditer(text):
            token = m.group(1)
            clean = token.removeprefix("<skill-dir>/")
            if "<" in clean or "[" in clean:  # placeholder such as docs/ideas/[idea-name].md
                conventions.add(token)
                continue
            sk = SKILL_PATH.match(clean)
            if sk:
                if sk.group(1) != skill_id:
                    external.add(sk.group(1))
                continue
            candidates = {clean, f"references/{clean}"}
            if clean in files or any(c in files for c in candidates):
                resolved.add(clean if clean in files else next(c for c in candidates if c in files))
            elif any(f == clean or f.endswith("/" + clean) for f in files):
                resolved.add(next(f for f in files if f == clean or f.endswith("/" + clean)))
            elif is_convention(clean):
                conventions.add(token)
            else:
                unresolved.add(token)
    resolved.discard("SKILL.md")  # the entrypoint is not a dependency of itself
    return {
        "resolvedResources": sorted(resolved),
        "projectConventionMentions": sorted(conventions),
        # mentions of the other three imported skills vs skills that are NOT imported
        "inPackSkillMentions": sorted(n for n in external if n in SKILLS),
        "externalSkillMentions": sorted(n for n in external if n not in SKILLS),
        "unresolved": sorted(unresolved),
    }


def collect(repo: str, commit: str) -> dict:
    top = git(repo, "ls-tree", "--name-only", commit, "skills/").decode().split()
    repo_skill_ids = {Path(p).name for p in top}
    skills = {}
    for sid in SKILLS:
        if sid not in repo_skill_ids:
            fail(f"skill '{sid}' is not present at commit {commit}")
        entries = ls_tree(repo, commit, f"skills/{sid}")
        files: dict[str, bytes] = {}
        meta: dict[str, dict] = {}
        for e in entries:
            if e["type"] != "blob" or e["mode"] not in ("100644", "100755"):
                fail(f"{e['path']}: unsupported git entry (mode {e['mode']}, type {e['type']}); "
                     "symlinks and submodules are rejected")
            rel = e["path"][len(f"skills/{sid}/"):]
            if rel.startswith(("/", "../")) or "/../" in rel or "\\" in rel:
                fail(f"{e['path']}: unsafe path")
            data = git(repo, "cat-file", "blob", e["oid"])
            if blob_id(data, len(e["oid"])) != e["oid"]:
                fail(f"{e['path']}: blob content does not match its git object id")
            files[rel] = data
            meta[rel] = {"gitBlobSha": e["oid"], "upstreamMode": e["mode"]}
        if "SKILL.md" not in files:
            fail(f"skill '{sid}' has no SKILL.md")
        skills[sid] = {"files": files, "meta": meta}
    for sid, s in skills.items():
        s["refs"] = scan_references(sid, s["files"], repo_skill_ids)
        if s["refs"]["unresolved"]:
            fail(f"skill '{sid}' has unresolved references: {s['refs']['unresolved']}")
    return skills


def collect_reference_only(repo: str, commit: str) -> dict[str, tuple[bytes, str]]:
    """Upstream eval cases and fixtures for the four skills (not loaded at runtime)."""
    out: dict[str, tuple[bytes, str]] = {}
    for sid in SKILLS:
        for e in ls_tree(repo, commit, f"evals/cases/{sid}.json"):
            out[e["path"]] = (git(repo, "cat-file", "blob", e["oid"]), e["oid"])
        for e in ls_tree(repo, commit, "evals/fixtures"):
            parts = e["path"].split("/")
            if len(parts) >= 4 and parts[2].startswith(sid):
                out[e["path"]] = (git(repo, "cat-file", "blob", e["oid"]), e["oid"])
    return out


def aggregate(file_infos: list[dict]) -> str:
    lines = [f"{f['path']}\0{f['sha256']}" for f in sorted(file_infos, key=lambda f: f["path"])]
    return sha256("\n".join(lines).encode())


def build_lock(repo: str, commit: str, skills: dict, extras: dict) -> tuple[dict, str]:
    plugin = json.loads(git(repo, "cat-file", "blob", f"{commit}:plugin.json"))
    plugin_version = plugin.get("version", "0")
    license_blob = git(repo, "cat-file", "blob", f"{commit}:LICENSE")
    commit_date = git(repo, "show", "-s", "--format=%cI", commit).decode().strip()
    subject = git(repo, "show", "-s", "--format=%s", commit).decode().strip()
    pack_version = f"{plugin_version}+{commit[:12]}"
    lock = {
        "lockSchema": LOCK_SCHEMA,
        "packVersion": pack_version,
        "sourceRepository": UPSTREAM_REPOSITORY,
        "homepage": plugin.get("homepage"),
        "sourceCommit": commit,
        "sourceCommitDate": commit_date,
        "sourceCommitSubject": subject,
        "upstreamPluginVersion": plugin_version,
        "license": plugin.get("license", "MIT"),
        "licenseFile": "LICENSE",
        "licenseSha256": sha256(license_blob),
        "importPolicy": {
            "scriptsAreExecutable": False,
            "scriptsAutoExecuted": False,
            "originalFilesModified": False,
        },
        "skills": {},
        "referenceOnly": [],
    }
    for sid in SKILLS:
        s = skills[sid]
        infos = []
        for rel in sorted(s["files"]):
            data = s["files"][rel]
            role = classify_role(rel)
            infos.append({
                "path": rel,
                "role": role,
                "size": len(data),
                "sha256": sha256(data),
                "gitBlobSha": s["meta"][rel]["gitBlobSha"],
                "executable": False,
            })
        fm = parse_frontmatter(s["files"]["SKILL.md"].decode("utf-8"))
        if fm.get("name") != sid:
            fail(f"skill '{sid}': frontmatter name {fm.get('name')!r} does not match directory")
        refs = s["refs"]
        lock["skills"][sid] = {
            "skillId": sid,
            "version": pack_version,
            "sourcePath": f"skills/{sid}",
            "description": fm.get("description", ""),
            "entrypoint": "SKILL.md",
            "files": infos,
            "checksum": aggregate(infos),
            "dependencies": refs["resolvedResources"],
            "projectConventionMentions": refs["projectConventionMentions"],
            "inPackSkillMentions": refs["inPackSkillMentions"],
            "externalSkillMentions": refs["externalSkillMentions"],
        }
    for path in sorted(extras):
        data, oid = extras[path]
        lock["referenceOnly"].append({
            "path": path, "role": "reference-only", "size": len(data),
            "sha256": sha256(data), "gitBlobSha": oid, "executable": False,
        })
    return lock, pack_version


def write_pack(dest: Path, repo: str, commit: str, skills: dict, extras: dict, lock: dict) -> None:
    for sid in SKILLS:
        for rel, data in skills[sid]["files"].items():
            target = dest / "skills" / sid / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o644)  # never executable
    for path, (data, _oid) in extras.items():
        target = dest / "reference-only" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o644)
    (dest / "LICENSE").write_bytes(git(repo, "cat-file", "blob", f"{commit}:LICENSE"))
    (dest / "README.md").write_text(
        "# Vendored upstream skills (do not edit)\n\n"
        f"Source: {UPSTREAM_REPOSITORY}\nCommit: {commit}\nLicense: MIT (see LICENSE)\n\n"
        "Files under `skills/` are byte-identical copies of the upstream commit. "
        "They are verified against `pack.lock.json` every time they are loaded. "
        "To update, import a NEW pack version with `tools/import_skills.py`; "
        "never edit these files.\n",
        encoding="utf-8",
    )
    lock_text = json.dumps(
        {**lock, "importedAt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
        ensure_ascii=False, indent=2, sort_keys=True,
    ) + "\n"
    (dest / LOCK_NAME).write_text(lock_text, encoding="utf-8")


def same_content(existing: dict, lock: dict) -> bool:
    keys = ("packVersion", "sourceCommit", "skills", "referenceOnly", "licenseSha256")
    return all(existing.get(k) == lock.get(k) for k in keys)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True, help="path to a local clone of agent-skills (treated as untrusted data)")
    ap.add_argument("--commit", required=True, help="full commit SHA to pin")
    ap.add_argument("--dest", required=True, help="vendor root directory")
    args = ap.parse_args(argv)

    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", args.commit):
        fail("--commit must be a full 40/64-hex commit id (no branch names: pins must be immutable)")
    resolved = git(args.repo, "rev-parse", "--verify", f"{args.commit}^{{commit}}").decode().strip()
    if resolved != args.commit:
        fail(f"commit resolves to {resolved}, expected {args.commit}")

    skills = collect(args.repo, args.commit)
    extras = collect_reference_only(args.repo, args.commit)
    lock, pack_version = build_lock(args.repo, args.commit, skills, extras)

    dest = Path(args.dest) / f"agent-skills@{args.commit[:12]}"
    lock_path = dest / LOCK_NAME
    if lock_path.exists():
        existing = json.loads(lock_path.read_text(encoding="utf-8"))
        if same_content(existing, lock):
            print(f"already imported, content identical: {dest}")
            return 0
        fail(f"{dest} exists with different content; refusing to replace a pinned pack. "
             "Import a new commit instead.")
    write_pack(dest, args.repo, args.commit, skills, extras, lock)
    n_files = sum(len(s["files"]) for s in skills.values())
    print(f"imported pack {pack_version} -> {dest}")
    print(f"  skills: {', '.join(SKILLS)}")
    print(f"  files: {n_files} skill files + {len(extras)} reference-only files")
    for sid, info in lock["skills"].items():
        print(f"  - {sid}: {len(info['files'])} file(s), deps={info['dependencies']}, "
              f"external mentions={info['externalSkillMentions']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
