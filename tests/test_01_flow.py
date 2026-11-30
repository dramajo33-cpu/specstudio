from conftest import complete_all, drive_idea, drive_interview, drive_spec


def test_four_stage_flow_end_to_end(api):
    pid = api.new_project()
    p = api.get(f"/api/projects/{pid}").json()
    assert [s["status"] for s in p["stages"]] == ["active", "locked", "locked", "locked"]
    assert p["progress"] == 0.0

    s = drive_interview(api, pid)
    assert [m["role"] for m in s["messages"]] == ["assistant", "user", "assistant", "user", "assistant"]
    assert s["messages"][-1]["kind"] == "restate" and s["output_status"] == "review"
    assert s["blockers"] == []
    r = api.approve(pid, "interview")
    assert r["next_stage"] == "idea-refine"

    s = drive_idea(api, pid)
    assert s["output_status"] == "review"
    api.approve(pid, "idea-refine")

    s = drive_spec(api, pid)
    assert s["output_status"] == "review"
    api.approve(pid, "spec")

    api.run(pid, "planning")
    done = api.approve(pid, "planning")
    assert done["project_completed"] is True
    p = api.get(f"/api/projects/{pid}").json()
    assert p["progress"] == 100.0 and p["project"]["status"] == "completed"
    paths = {d["file_path"] for d in api.get(f"/api/projects/{pid}/documents").json()["documents"]}
    assert paths == {"01-interview/statement-of-intent.md", "02-idea-refine/idea-refinement.md", "03-specification/specification.md",
                     "04-planning/tasks/plan.md", "04-planning/tasks/todo.md"}
