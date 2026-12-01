from __future__ import annotations

import threading

from conftest import Api, drive_idea, drive_interview, drive_spec, make_settings
from fakes import ScriptedProvider
from specstudio.app import create_app
from specstudio.services import auth


class NamedScriptedProvider(ScriptedProvider):
    def __init__(self, provider_id: str):
        super().__init__()
        self.name = provider_id
        self.display_name = provider_id.replace("-", " ").title()


def _project_snapshot(api: Api, project_id: str) -> dict:
    stage_keys = ("interview", "idea-refine", "spec", "planning")
    return {
        "project": api.get(f"/api/projects/{project_id}").json(),
        "documents": api.get(f"/api/projects/{project_id}/documents").json(),
        "stages": {key: api.stage(project_id, key) for key in stage_keys},
    }


def _configure_providers(api: Api, providers: list[NamedScriptedProvider]) -> dict[str, str]:
    models = {}
    for provider in providers:
        provider_id = provider.name
        model = f"model-{provider_id}"
        selected = api.put("/api/ai/provider", {"provider": provider_id})
        assert selected.status_code == 200, selected.text
        saved = api.put("/api/ai/key", {
            "provider": provider_id,
            "api_key": f"good-{provider_id}-key-123456",
            "model": model,
        })
        assert saved.status_code == 200, saved.text
        assert saved.json()["saved"] is True
        assert saved.json()["ready"] is True
        models[provider_id] = model
    return models


def test_four_stage_workflow_survives_provider_switches_without_project_data_loss(tmp_path):
    auth.reset_throttle()
    providers = [
        NamedScriptedProvider("edenai"),
        NamedScriptedProvider("openai"),
        NamedScriptedProvider("anthropic"),
        NamedScriptedProvider("gemini"),
    ]
    app = create_app(
        make_settings(tmp_path, sync_runs=True, ai_default_provider="edenai"),
        providers=providers,
    )
    api = Api(app, providers[0])
    try:
        api.register()
        models = _configure_providers(api, providers)
        project_id = api.new_project()

        provider_for_stage = {
            "interview": "openai",
            "idea-refine": "anthropic",
            "spec": "gemini",
            "planning": "edenai",
        }
        for stage_key, provider_id in provider_for_stage.items():
            before = _project_snapshot(api, project_id)
            selected = api.put("/api/ai/provider", {"provider": provider_id})
            assert selected.status_code == 200, selected.text
            assert selected.json()["active_provider"] == provider_id
            assert _project_snapshot(api, project_id) == before

            if stage_key == "interview":
                stage = drive_interview(api, project_id)
                assert stage["output_status"] == "review"
                api.approve(project_id, "interview")
            elif stage_key == "idea-refine":
                stage = drive_idea(api, project_id)
                assert stage["output_status"] == "review"
                api.approve(project_id, "idea-refine")
            elif stage_key == "spec":
                stage = drive_spec(api, project_id)
                assert stage["output_status"] == "review"
                api.approve(project_id, "spec")
            else:
                api.run(project_id, "planning")
                result = api.approve(project_id, "planning")
                assert result["project_completed"] is True

        conn = app.state.container.connect()
        try:
            rows = conn.execute(
                "SELECT s.stage_key,r.provider_id,r.model FROM agent_runs r "
                "JOIN stages s ON s.id=r.stage_id WHERE r.project_id=? ORDER BY r.created_at,r.id",
                (project_id,),
            ).fetchall()
            assert rows
            assert all(row["provider_id"] == provider_for_stage[row["stage_key"]] for row in rows)
            assert all(row["model"] == models[row["provider_id"]] for row in rows)
        finally:
            conn.close()

        for provider in providers:
            used_stages = {call["stage"] for call in provider.calls}
            expected_stage = next((stage for stage, pid in provider_for_stage.items() if pid == provider.name), None)
            assert used_stages == ({expected_stage} if expected_stage else set())

        summary = api.get(f"/api/projects/{project_id}").json()
        assert summary["project"]["status"] == "completed"
        assert summary["progress"] == 100.0
        assert {d["file_path"] for d in api.get(f"/api/projects/{project_id}/documents").json()["documents"]} == {
            "01-interview/statement-of-intent.md",
            "02-idea-refine/idea-refinement.md",
            "03-specification/specification.md",
            "04-planning/tasks/plan.md",
            "04-planning/tasks/todo.md",
        }
        settings_view = api.get("/api/ai/settings").json()
        assert settings_view["active_provider"] == "edenai"
        assert all(item["configured"] and item["ready"] for item in settings_view["providers"])
    finally:
        api.c.close()
        app.state.container.runs.shutdown()


def test_async_run_keeps_enqueued_provider_when_active_provider_changes(tmp_path):
    auth.reset_throttle()
    edenai = NamedScriptedProvider("edenai")
    openai = NamedScriptedProvider("openai")
    app = create_app(
        make_settings(tmp_path, sync_runs=False, ai_default_provider="edenai"),
        providers=[edenai, openai],
    )
    api = Api(app, edenai)
    queued_ids: list[str] = []
    enqueued = threading.Event()
    try:
        api.register()
        models = _configure_providers(api, [edenai, openai])
        project_id = api.new_project()

        selected = api.put("/api/ai/provider", {"provider": "edenai"})
        assert selected.status_code == 200, selected.text

        def hold_execution(run_id: str) -> None:
            queued_ids.append(run_id)
            enqueued.set()

        app.state.container.runs._execute = hold_execution
        queued = api.run(project_id, "interview")
        assert queued["status"] == "queued"
        assert enqueued.wait(timeout=3)
        assert len(queued_ids) == 1

        conn = app.state.container.connect()
        try:
            pinned = conn.execute(
                "SELECT provider_id,model FROM agent_runs WHERE id=?",
                (queued_ids[0],),
            ).fetchone()
            assert tuple(pinned) == ("edenai", models["edenai"])
        finally:
            conn.close()

        selected = api.put("/api/ai/provider", {"provider": "openai"})
        assert selected.status_code == 200, selected.text

        conn = app.state.container.connect()
        try:
            app.state.container.runs._execute_inner(conn, queued_ids[0])
        finally:
            conn.close()

        assert {call["stage"] for call in edenai.calls} == {"interview"}
        assert openai.calls == []
        completed = app.state.container.connect()
        try:
            run = app.state.container.runs.view(completed, queued_ids[0])
            assert run["status"] == "succeeded"
            assert run["provider_id"] == "edenai"
            assert run["model"] == models["edenai"]
        finally:
            completed.close()
    finally:
        api.c.close()
        app.state.container.runs.shutdown()
