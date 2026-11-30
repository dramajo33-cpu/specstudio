"""Shared helpers for deterministic validation of model output and documents."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

FENCE_RE = re.compile(r"^(```|~~~)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
PLACEHOLDER_LINE = re.compile(r"^\s*(?:[-*]\s*(?:\[[ xX]\]\s*)?)?\[[^\]\n]{2,}\]\s*$")
TAG_RE = re.compile(r"\[(Fact|Assumption|Suggestion|Decision|Needs confirmation)\]", re.I)


@dataclass
class Report:
    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    def err(self, code: str, msg: str, **kw):
        self.errors.append({"code": code, "message": msg, **kw})

    def warn(self, code: str, msg: str, **kw):
        self.warnings.append({"code": code, "message": msg, **kw})

    @property
    def ok(self) -> bool:
        return not self.errors

    def merge(self, other: "Report"):
        self.errors += other.errors
        self.warnings += other.warnings
        return self

    def to_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings}

    def summary(self) -> str:
        return "; ".join(f"{e['code']}: {e['message']}" for e in self.errors)


def norm_heading(t: str) -> str:
    t = re.sub(r"^\s*(?:\d+|[a-z])[\.\)]\s*", "", t.strip(), flags=re.I)
    t = re.sub(r"[*_`:]", "", t)
    t = re.sub(r"\s+", " ", t).strip().lower()
    return t


def split_sections(md: str, min_level: int = 2, max_level: int = 2) -> list[dict]:
    """Return [{level, title, norm, body}] for H2 sections (code fences ignored).

    Sub-headings (### Phase 1, ### Checkpoint: …, ### Always) stay INSIDE their parent section's body, exactly as in the skills' own templates."""
    out: list[dict] = []
    cur = None
    in_fence = False
    for line in md.splitlines():
        if FENCE_RE.match(line.strip()):
            in_fence = not in_fence
        m = None if in_fence else HEADING_RE.match(line)
        if m and min_level <= len(m.group(1)) <= max_level:
            cur = {"level": len(m.group(1)), "title": m.group(2).strip(), "norm": norm_heading(m.group(2)), "lines": []}
            out.append(cur)
        elif cur is not None:
            cur["lines"].append(line)
    for s in out:
        s["body"] = "\n".join(s.pop("lines")).strip()
    return out


def find_section(sections: list[dict], name: str) -> dict | None:
    n = norm_heading(name)
    for s in sections:
        if s["norm"] == n or s["norm"].startswith(n):
            return s
    return None


def body_is_empty(body: str, min_chars: int = 8) -> bool:
    if not body or len(body.strip()) < min_chars:
        return True
    lines = [l for l in body.splitlines() if l.strip()]
    return all(PLACEHOLDER_LINE.match(l) for l in lines)


def has_placeholders(md: str) -> list[str]:
    out, in_fence = [], False
    for l in md.splitlines():
        if FENCE_RE.match(l.strip()):
            in_fence = not in_fence
        if not in_fence and PLACEHOLDER_LINE.match(l):
            out.append(l.strip()[:80])
    return out


def count_list_items(body: str, checkbox: bool | None = None) -> int:
    n = 0
    for l in body.splitlines():
        m = re.match(r"^\s*[-*]\s+(\[[ xX]\]\s+)?\S", l) or re.match(r"^\s*\d+[.)]\s+\S", l)
        if m:
            if checkbox is None or (checkbox is True and m.lastindex and m.group(1)) or (checkbox is False and not (m.lastindex and m.group(1))):
                n += 1
    return n


def top_level_bullets(body: str) -> list[str]:
    out = []
    for l in body.splitlines():
        m = re.match(r"^[-*]\s+(?:\[[ xX]\]\s+)?(.+)$", l) or re.match(r"^\d+[.)]\s+(.+)$", l)
        if m:
            out.append(m.group(1).strip())
    return out


def has_code_block(body: str) -> bool:
    return bool(re.search(r"^```", body, re.M)) or bool(re.search(r"`[^`\n]{3,}`", body))


KEBAB = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
FORBIDDEN_KEYS = {"next_stage", "approve", "approved", "approval", "stage_status", "transition", "set_state",
                  "advance", "complete_stage", "unlock", "project_state", "stage_transition"}
MEMORY_TYPES = {"fact", "assumption", "suggestion", "open_question", "contradiction", "constraint", "hypothesis"}
