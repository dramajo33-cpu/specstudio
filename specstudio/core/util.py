from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def new_id() -> str:
    return str(uuid.uuid4())


def is_uuid(v: object) -> bool:
    return isinstance(v, str) and bool(UUID_RE.match(v))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def jdump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def jload(text, default=None):
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def norm_text(s: str) -> str:
    """Normalisation used to detect repeated questions (Arabic + Latin)."""
    s = s.lower()
    s = re.sub(r"[ً-ٰٟـ]", "", s)          # tashkeel / tatweel
    s = re.sub(r"[إأآا]", "ا", s)
    s = s.replace("ى", "ي").replace("ة", "ه")
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def jaccard(a: str, b: str) -> float:
    sa, sb = set(norm_text(a).split()), set(norm_text(b).split())
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]
