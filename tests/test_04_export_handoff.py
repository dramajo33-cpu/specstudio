"""Content-focused export: partial projects are useful handoffs, with no runtime archive data."""
from __future__ import annotations

import io
import zipfile

from conftest import complete_all, drive_idea, drive_interview


def export_files(api, pid):
    response = api.get(f"/api/projects/{pid}/export")
    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.testzip() is None
    names = archive.namelist()
    assert names and all(name.startswith("project-export/") for name in names)
    return {name.removeprefix("project-export/"): archive.read(name).decode("utf-8") for name in names}


def assert_no_runtime_payload(files):
    names = set(files)
    assert not any(name.startswith(("skills/", "database/", "history/", "memory/")) for name in names)
    assert not {"manifest.json", "project.json", "database/records.json"} & names
    assert "README.md" in names and "project-overview.md" in names


def test_new_project_export_has_overview_without_empty_stage_documents(api):
    pid = api.new_project("مشروع عربي", "منصة تساعد المطور على تحويل الفكرة إلى منتج.")
    files = export_files(api, pid)
    assert_no_runtime_payload(files)
    assert "مشروع عربي" in files["project-overview.md"]
    assert "منصة تساعد المطور" in files["project-overview.md"]
    assert "لم تبدأ" in files["README.md"]
    assert not any(name.startswith(("01-interview/", "02-idea-refine/", "03-specification/", "04-planning/", "documents/"))
                   for name in files)


def test_interview_handoff_includes_questions_answers_and_unanswered_question(api):
    pid = api.new_project()
    api.run(pid, "interview")
    pending = api.stage(pid, "interview")["questions"]
    files = export_files(api, pid)
    assert_no_runtime_payload(files)
    qa = files["01-interview/questions-and-answers.md"]
    assert pending and all(q["question_text"] in qa for q in pending)
    assert "لا توجد إجابة محفوظة" in qa
    assert "**الحالة:** pending" in qa

    # A completed interview keeps every answer version, the transcript, and the actual output.
    other = api.new_project("مقابلة مكتملة", "فكرة مقابلة مكتملة")
    state = drive_interview(api, other)
    api.approve(other, "interview")
    files = export_files(api, other)
    assert_no_runtime_payload(files)
    qa = files["01-interview/questions-and-answers.md"]
    for question in state["questions"]:
        assert question["question_text"] in qa
        for answer in question.get("answers", []):
            assert answer["answer_text"] in qa
    assert "01-interview/conversation.md" in files
    assert "01-interview/interview-results.md" in files
    assert "— معتمدة (v1)" in files["01-interview/interview-results.md"]
    assert not any(name.startswith(("02-idea-refine/", "03-specification/", "04-planning/")) for name in files)


def test_idea_refine_export_adds_its_actual_results_only(api):
    pid = api.new_project()
    drive_interview(api, pid)
    api.approve(pid, "interview")
    drive_idea(api, pid)
    api.approve(pid, "idea-refine")
    files = export_files(api, pid)
    assert_no_runtime_payload(files)
    assert "02-idea-refine/refined-idea.md" in files
    assert "02-idea-refine/conversation.md" in files
    assert "02-idea-refine/ideas-and-directions.md" in files
    assert "تصور 1" in files["02-idea-refine/ideas-and-directions.md"]
    assert "الاتجاه الموصى به" in files["02-idea-refine/ideas-and-directions.md"]
    assert not any(name.startswith(("03-specification/", "04-planning/")) for name in files)


def test_full_handoff_contains_spec_planning_history_and_no_secrets(api):
    pid = api.new_project()
    complete_all(api, pid)
    before = api.get(f"/api/projects/{pid}").json()
    db = api.app.state.container.connect()
    try:
        counts_before = {table: db.execute(f"SELECT COUNT(*) FROM {table} WHERE project_id=?", (pid,)).fetchone()[0]
                         for table in ("messages", "questions", "answers", "project_memory", "decisions", "documents",
                                       "document_versions", "approvals", "stage_transitions", "project_events")}
        event_before = db.execute("SELECT MAX(sequence_number) FROM project_events WHERE project_id=?", (pid,)).fetchone()[0]
    finally:
        db.close()

    files = export_files(api, pid)
    assert_no_runtime_payload(files)
    required = {
        "02-idea-refine/refined-idea.md", "03-specification/technical-specification.md",
        "03-specification/requirements.md", "03-specification/assumptions-and-capabilities.md",
        "04-planning/implementation-plan.md", "04-planning/tasks.md",
        "engineering-record/decisions.md",
        "engineering-record/document-register.md", "engineering-record/progress-and-approvals.md",
    }
    assert required <= set(files)
    assert "مهام" in files["04-planning/implementation-plan.md"] or "Task" in files["04-planning/implementation-plan.md"]
    assert "completed" in files["README.md"] or "مكتملة" in files["README.md"]
    assert "good-key-1234567890abcdef" not in "\n".join(files.values())
    assert all(content for content in files.values())

    db = api.app.state.container.connect()
    try:
        counts_after = {table: db.execute(f"SELECT COUNT(*) FROM {table} WHERE project_id=?", (pid,)).fetchone()[0]
                        for table in counts_before}
        event_after = db.execute("SELECT MAX(sequence_number) FROM project_events WHERE project_id=?", (pid,)).fetchone()[0]
    finally:
        db.close()
    after = api.get(f"/api/projects/{pid}").json()
    assert counts_after == counts_before
    assert event_after == event_before
    assert after == before

