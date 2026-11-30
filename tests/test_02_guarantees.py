"""Guarantees the spec calls out explicitly (security, gating, immediate save, restore, versioning). No network."""
import io
import json
import secrets
import zipfile

from conftest import GOOD_KEY, Api, complete_all, drive_interview, make_settings
from fakes import ScriptedProvider
from specstudio.app import create_app
from specstudio.services import auth


def _fresh_client(app, prov):
    return Api(app, prov)


def test_key_never_returned_or_exported(api):
    view = api.get("/api/ai/settings")
    assert view.status_code == 200
    assert GOOD_KEY not in view.text
    pid = api.new_project()
    drive_interview(api, pid)
    assert GOOD_KEY in api.provider.keys_seen          # the server (and only it) used the key
    blob = api.get(f"/api/projects/{pid}/export").content
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for n in z.namelist():
            assert GOOD_KEY.encode() not in z.read(n), n
    for path in ("/api/projects", f"/api/projects/{pid}/state", f"/api/projects/{pid}/events"):
        assert GOOD_KEY not in api.get(path).text


def test_ai_blocked_until_key_verified(make_api):
    a, _ = make_api()
    a.register()
    pid = a.new_project()
    r = a.post(f"/api/projects/{pid}/stages/interview/runs")
    assert r.status_code >= 400
    assert a.provider.calls == []
    bad = a.put("/api/ai/key", {"api_key": "bad-key-000", "model": "openai/gpt-latest"})
    assert bad.status_code == 200 and bad.json()["saved"] is False       # reported, but NOT stored
    assert bad.json()["test_result"] == "invalid_api_key"
    assert "bad-key-000" not in bad.text
    r = a.post(f"/api/projects/{pid}/stages/interview/runs")
    assert r.status_code >= 400 and a.provider.calls == []               # still blocked


def test_stage_gating(api):
    pid = api.new_project()
    r = api.post(f"/api/projects/{pid}/stages/idea-refine/runs")
    assert r.status_code >= 400                         # locked stage cannot run
    r = api.post(f"/api/projects/{pid}/stages/interview/approve", {"explicit": True})
    assert r.status_code >= 400                         # nothing to approve yet
    drive_interview(api, pid)
    r = api.post(f"/api/projects/{pid}/stages/interview/approve", {})
    assert r.status_code >= 400                         # approval must be explicit
    api.approve(pid, "interview")


def test_answer_idempotent_and_survives_provider_failure(api):
    pid = api.new_project()
    api.run(pid, "interview")
    q = next(q for q in api.stage(pid, "interview")["questions"] if q["status"] == "pending")
    key = secrets.token_hex(8)
    body = {"text": "أنا مطوّر مستقل.", "classification": "confirmed", "idempotency_key": key}
    api.provider.fail_next = 1
    r1 = api.post(f"/api/projects/{pid}/questions/{q['id']}/answers", body)
    r2 = api.post(f"/api/projects/{pid}/questions/{q['id']}/answers", body)   # client retry
    assert r1.status_code == 200 and r2.status_code == 200
    qs = api.get(f"/api/projects/{pid}/questions").json()["questions"]
    answered = [x for x in qs if x["id"] == q["id"]][0]
    assert answered["status"] == "answered"
    st = api.stage(pid, "interview")
    user_msgs = [m for m in st["messages"] if m["role"] == "user"]
    assert len(user_msgs) == 1                           # no duplicate despite retry + provider failure
    assert user_msgs[0]["content"] == "أنا مطوّر مستقل."


def test_same_key_different_content_rejected(api):
    pid = api.new_project()
    api.run(pid, "interview")
    q = next(q for q in api.stage(pid, "interview")["questions"] if q["status"] == "pending")
    key = secrets.token_hex(8)
    assert api.post(f"/api/projects/{pid}/questions/{q['id']}/answers", {"text": "أ", "idempotency_key": key}).status_code == 200
    assert api.post(f"/api/projects/{pid}/questions/{q['id']}/answers", {"text": "ب", "idempotency_key": key}).status_code == 409


def test_state_restored_after_restart_and_rebuildable(tmp_path):
    auth.reset_throttle()
    s = make_settings(tmp_path)
    prov = ScriptedProvider()
    a = Api(create_app(s, prov), prov)
    a.register()
    a.set_key()
    pid = a.new_project()
    drive_interview(a, pid)
    before = a.get(f"/api/projects/{pid}/state").json()
    msgs_before = a.stage(pid, "interview")["messages"]

    auth.reset_throttle()
    b = Api(create_app(s, ScriptedProvider()), ScriptedProvider())      # "browser closed, server restarted"
    b.login("alice")
    after = b.get(f"/api/projects/{pid}/state").json()
    assert after == before
    assert [m["id"] for m in b.stage(pid, "interview")["messages"]] == [m["id"] for m in msgs_before]
    rebuilt = b.post(f"/api/projects/{pid}/state/rebuild").json()
    for k in ("current_stage_id", "stage_status", "active_skill", "pending_question_id"):
        if k in before:
            assert rebuilt.get(k) == before[k], k


def test_projects_isolated_between_users(make_api):
    a, _ = make_api()
    a.register("alice")
    a.set_key()
    pid = a.new_project()
    b = Api(a.app, a.provider)
    b.register("bob")
    assert b.get(f"/api/projects/{pid}").status_code == 404
    assert b.get(f"/api/projects/{pid}/export").status_code == 404
    assert pid not in b.get("/api/projects").text


def test_requires_login(make_api):
    a, _ = make_api()
    assert a.get("/api/projects").status_code == 401


def test_export_is_engineering_handoff_not_runtime_restore_archive(api):
    pid = api.new_project()
    complete_all(api, pid)
    blob = api.get(f"/api/projects/{pid}/export").content
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        assert z.testzip() is None
        raw = z.namelist()
        assert raw and all(n.startswith("project-export/") for n in raw)
        names = {n.removeprefix("project-export/") for n in raw}
        assert {"README.md", "project-overview.md", "01-interview/interview-results.md",
                "02-idea-refine/refined-idea.md", "03-specification/technical-specification.md",
                "04-planning/implementation-plan.md", "engineering-record/progress-and-approvals.md"} <= names
        assert not any(n.startswith(("skills/", "database/", "history/", "memory/")) for n in names)
        assert not {"manifest.json", "project.json"} & names


def test_import_rejects_non_zip_and_zip_slip(api):
    r = api.c.post("/api/projects/import", content=b"not a zip", headers=api._h({"Content-Type": "application/zip"}))
    assert r.status_code >= 400
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../../evil.txt", "x")
        z.writestr("manifest.json", "{}")
    r = api.c.post("/api/projects/import", content=buf.getvalue(), headers=api._h({"Content-Type": "application/zip"}))
    assert r.status_code >= 400


def test_editing_approved_document_creates_new_version(api):
    pid = api.new_project()
    drive_interview(api, pid)
    api.approve(pid, "interview")
    docs = api.get(f"/api/projects/{pid}/documents").json()["documents"]
    d = next(x for x in docs if x["file_path"].endswith("statement-of-intent.md"))
    full = api.get(f"/api/projects/{pid}/documents/{d['id']}").json()
    old_versions = full["versions"]
    approved = [v for v in old_versions if v.get("approval_status") == "approved"]
    assert approved
    base = approved[-1]["id"]
    content = full["document"]["content"] + "\n\n(تعديل)\n"
    r = api.put(f"/api/projects/{pid}/documents/{d['id']}", {"base_version_id": base, "content": content, "change_summary": "تعديل"})
    assert r.status_code == 200, r.text
    after = api.get(f"/api/projects/{pid}/documents/{d['id']}").json()
    assert len(after["versions"]) == len(old_versions) + 1                       # nothing replaced or deleted
    assert base in [v["id"] for v in after["versions"]]
    # stale base is refused instead of overwriting
    r = api.put(f"/api/projects/{pid}/documents/{d['id']}", {"base_version_id": base, "content": content + "x", "change_summary": "x"})
    assert r.status_code in (409, 422, 400)


def test_reopened_stage_keeps_approval_and_requires_a_new_review_version(api):
    pid = api.new_project()
    drive_interview(api, pid)
    api.approve(pid, "interview")
    project = api.get(f"/api/projects/{pid}").json()
    interview = next(s for s in project["stages"] if s["key"] == "interview")
    approved_id = interview["approved_version_id"]

    r = api.post(f"/api/projects/{pid}/stages/interview/reopen", {"reason": "تعديل بيان النية"})
    assert r.status_code == 200, r.text
    reopened = api.stage(pid, "interview")
    assert reopened["stage"]["status"] == "active"
    assert reopened["output_status"] == "approved"
    assert any("إصدار معتمد سابقًا" in b for b in reopened["blockers"])
    blocked = api.post(f"/api/projects/{pid}/stages/interview/approve", {"explicit": True})
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "approved_previous"

    doc = next(d for d in reopened["documents"] if d["document_type"] == "statement_of_intent")
    original = doc["content"]
    edited = api.put(f"/api/projects/{pid}/documents/{doc['id']}", {
        "base_version_id": approved_id, "content": original + "\n\nتعديل بعد إعادة الفتح.\n",
        "change_summary": "تعديل بعد إعادة الفتح",
    })
    assert edited.status_code == 200, edited.text
    new_id = edited.json()["version"]["id"]
    assert edited.json()["version"]["approval_status"] == "draft"
    assert api.get(f"/api/projects/{pid}/documents/{doc['id']}/versions/{approved_id}").json()["version"]["approval_status"] == "approved"

    submitted = api.post(f"/api/projects/{pid}/documents/{doc['id']}/versions/{new_id}/submit")
    assert submitted.status_code == 200 and submitted.json()["submitted"] is True
    assert api.get(f"/api/projects/{pid}/documents/{doc['id']}/versions/{approved_id}").json()["version"]["approval_status"] == "approved"
    ready = api.stage(pid, "interview")
    assert ready["output_status"] == "review" and ready["blockers"] == []
    api.approve(pid, "interview")


def test_progress_is_derived_not_fake(api):
    pid = api.new_project()
    assert api.get(f"/api/projects/{pid}").json()["progress"] == 0.0
    drive_interview(api, pid)
    mid = api.get(f"/api/projects/{pid}").json()["progress"]
    assert 0 < mid < 100                                                       # partial, derived from stage state
    api.approve(pid, "interview")
    after = api.get(f"/api/projects/{pid}").json()["progress"]
    assert mid < after < 100                                                   # approval raises it; nothing is cosmetic


def test_two_projects_can_share_decision_keys(api):
    """Regression: decisions were UNIQUE(decision_key, version) globally, so a 2nd project's identical key collided."""
    p1, p2 = api.new_project("أ"), api.new_project("ب")
    complete_all(api, p1)
    complete_all(api, p2)
    d1 = api.get(f"/api/projects/{p1}/decisions").json()
    d2 = api.get(f"/api/projects/{p2}/decisions").json()
    assert json.dumps(d1) and json.dumps(d2)
    assert api.get(f"/api/projects/{p1}").json()["project"]["status"] == "completed"
    assert api.get(f"/api/projects/{p2}").json()["project"]["status"] == "completed"
