from __future__ import annotations

import base64
import os
import secrets
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from starlette.testclient import TestClient  # noqa: E402

from fakes import ScriptedProvider  # noqa: E402
from specstudio.app import create_app  # noqa: E402
from specstudio.config import Settings  # noqa: E402
from specstudio.services import auth  # noqa: E402

GOOD_KEY = "good-key-1234567890abcdef"


class Api:
    """Thin client that carries the session cookie + CSRF header like the real SPA does."""

    def __init__(self, app, provider: ScriptedProvider):
        self.app, self.provider = app, provider
        self.c = TestClient(app, base_url="http://testserver", raise_server_exceptions=False)
        self.csrf: str | None = None
        self.user: dict | None = None

    def _h(self, extra=None):
        h = {"X-CSRF-Token": self.csrf} if self.csrf else {}
        h.update(extra or {})
        return h

    def get(self, path, **kw):
        return self.c.get(path, headers=self._h(kw.pop("headers", None)), **kw)

    def post(self, path, json=None, **kw):
        return self.c.post(path, json=json if json is not None else {}, headers=self._h(kw.pop("headers", None)), **kw)

    def put(self, path, json=None, **kw):
        return self.c.put(path, json=json if json is not None else {}, headers=self._h(kw.pop("headers", None)), **kw)

    def delete(self, path, **kw):
        return self.c.delete(path, headers=self._h(kw.pop("headers", None)), **kw)

    def register(self, username="alice", password="correct-horse-battery"):
        r = self.post("/api/auth/register", {"username": username, "password": password, "display_name": username})
        assert r.status_code == 200, r.text
        self.csrf, self.user = r.json()["csrf"], r.json()["user"]
        return r

    def login(self, username, password="correct-horse-battery"):
        r = self.post("/api/auth/login", {"username": username, "password": password})
        assert r.status_code == 200, r.text
        self.csrf, self.user = r.json()["csrf"], r.json()["user"]

    def set_key(self, key=GOOD_KEY, model="openai/gpt-latest"):
        r = self.put("/api/ai/key", {"api_key": key, "model": model})
        assert r.status_code == 200, r.text
        return r.json()

    def new_project(self, name="مشروع تجريبي", idea="أريد أداة تحوّل فكرتي إلى خطة تنفيذ."):
        r = self.post("/api/projects", {"name": name, "initial_idea": idea})
        assert r.status_code == 200, r.text
        return r.json()["project"]["id"]

    def stage(self, pid, key):
        r = self.get(f"/api/projects/{pid}/stages/{key}")
        assert r.status_code == 200, r.text
        return r.json()

    def run(self, pid, key):
        r = self.post(f"/api/projects/{pid}/stages/{key}/runs")
        assert r.status_code == 200, r.text
        return r.json()

    def wait_idle(self, pid, key, timeout=15):
        import time
        t0 = time.time()
        while time.time() - t0 < timeout:
            s = self.stage(pid, key)
            if not s["active_run"]:
                return s
            time.sleep(0.05)
        raise AssertionError("run did not finish")

    def answer_pending(self, pid, key, text, cls=None):
        s = self.stage(pid, key)
        q = next(q for q in s["questions"] if q["status"] == "pending")
        r = self.post(f"/api/projects/{pid}/questions/{q['id']}/answers",
                      {"text": text, "classification": cls, "idempotency_key": secrets.token_hex(8)})
        assert r.status_code == 200, r.text
        return r.json()

    def say(self, pid, key, text):
        r = self.post(f"/api/projects/{pid}/stages/{key}/messages", {"text": text, "idempotency_key": secrets.token_hex(8)})
        assert r.status_code == 200, r.text
        return r.json()

    def approve(self, pid, key, expect=200, **body):
        r = self.post(f"/api/projects/{pid}/stages/{key}/approve", {"explicit": True, **body})
        assert r.status_code == expect, r.text
        return r.json()


def make_settings(tmp_path: Path, **over) -> Settings:
    base = dict(data_dir=tmp_path / "data", sync_runs=True, allow_registration=True,
                master_key_b64=base64.b64encode(secrets.token_bytes(32)).decode())
    base.update(over)
    return Settings.from_env(**base)


@pytest.fixture
def provider():
    return ScriptedProvider()


@pytest.fixture
def make_api(tmp_path):
    def _make(provider=None, **over):
        auth.reset_throttle()
        prov = provider or ScriptedProvider()
        s = make_settings(tmp_path, **over)
        return Api(create_app(s, prov), prov), s
    return _make


@pytest.fixture
def api(make_api):
    a, _ = make_api()
    a.register()
    a.set_key()
    return a


def drive_interview(api: Api, pid: str):
    api.run(pid, "interview")
    api.answer_pending(pid, "interview", "أنا وحدي، كمطوّر مستقل أبني منتجي الأول خلال أسبوعين.", "confirmed")
    api.answer_pending(pid, "interview", "لا أقبل أن يكتب النظام الكود بدلًا عني.", "confirmed")
    return api.stage(pid, "interview")


def drive_idea(api: Api, pid: str):
    api.run(pid, "idea-refine")
    for t in ("مطوّر مستقل", "خطة تُنفَّذ دون إعادة", "ميزانية صفر"):
        api.answer_pending(pid, "idea-refine", t)
    api.say(pid, "idea-refine", "أعجبني التصور الثاني والثالث، لكن الأول مبالغ فيه.")
    api.say(pid, "idea-refine", "أميل إلى الاتجاه الأول؛ اكتب الوثيقة النهائية.")
    return api.stage(pid, "idea-refine")


def drive_spec(api: Api, pid: str, decompose: bool = False):
    api.run(pid, "spec")
    api.say(pid, "spec", "الافتراضات صحيحة، تابع.")
    return api.stage(pid, "spec")


def complete_all(api: Api, pid: str):
    drive_interview(api, pid)
    api.approve(pid, "interview")
    drive_idea(api, pid)
    api.approve(pid, "idea-refine")
    drive_spec(api, pid)
    api.approve(pid, "spec")
    api.run(pid, "planning")
    return api.approve(pid, "planning")
