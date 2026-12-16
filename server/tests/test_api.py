import json
import secrets
import time
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from local_coder.app import create_app
from local_coder.core import engine
from local_coder.repositories.store import Store


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "STATE", tmp_path / "artifacts")
    model = Mock(side_effect=RuntimeError("No model request was approved"))
    monkeypatch.setattr(engine, "api", model)
    app = create_app(control=tmp_path / "control", token="test-session-token")
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer test-session-token"
        yield client, app, model


def wait_for(client, run_id, condition):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = client.get(f"/api/v1/runs/{run_id}").json()
        if condition(result):
            return result
        time.sleep(0.04)
    raise AssertionError(f"Run did not reach expected state: {result}")


def create(client, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "fix.py").write_text("result = 1\n")
    response = client.post(
        "/api/v1/runs",
        json={
            "project_path": str(project),
            "task": "Fix result",
            "verify_command": "python3 -c 'import fix; assert fix.result == 2'",
        },
    )
    assert response.status_code == 202, response.text
    return response.json()["id"], project


def decision(client, approval, value="approve"):
    return client.post(
        f"/api/v1/approvals/{approval['id']}/decision",
        json={"challenge": approval["challenge"], "decision": value},
    )


def test_authentication_origin_and_host_boundaries(studio):
    client, _, _ = studio
    assert client.get("/api/v1/health", headers={"Authorization": ""}).status_code == 200
    assert client.get("/api/v1/runs", headers={"Authorization": ""}).status_code == 401
    assert client.get("/api/v1/runs", headers={"Origin": "https://untrusted.example"}).status_code == 403
    assert client.get("/api/v1/health", headers={"Host": "untrusted.example"}).status_code == 400


def test_unknown_fields_and_missing_resources(studio):
    client, _, _ = studio
    assert (
        client.post(
            "/api/v1/runs", json={"project_path": "/tmp", "task": "test", "auto_approve": True}
        ).status_code
        == 422
    )
    assert client.get("/api/v1/runs/missing").status_code == 404


def test_setup_denial_prevents_source_snapshot_and_model_call(studio, tmp_path):
    client, _, model = studio
    run_id, project = create(client, tmp_path)
    current = wait_for(client, run_id, lambda row: row["approval"] is not None)
    assert current["run"]["artifact_path"] is None
    assert current["approval"]["action"] == "Set up an isolated coding run"
    approval = current["approval"]
    assert decision(client, approval, "deny").status_code == 200
    final = wait_for(client, run_id, lambda row: row["run"]["status"] == "permission_denied")
    assert final["run"]["artifact_path"] is None
    assert (project / "fix.py").read_text() == "result = 1\n"
    model.assert_not_called()
    assert decision(client, approval, "approve").status_code == 409


def test_one_active_run_and_wrong_challenge(studio, tmp_path):
    client, _, _ = studio
    run_id, project = create(client, tmp_path)
    current = wait_for(client, run_id, lambda row: row["approval"] is not None)
    assert (
        client.post("/api/v1/runs", json={"project_path": str(project), "task": "another"}).status_code == 409
    )
    approval = current["approval"]
    assert (
        client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            json={"challenge": "incorrect-challenge", "decision": "approve"},
        ).status_code
        == 409
    )
    assert client.get(f"/api/v1/runs/{run_id}").json()["approval"]["status"] == "pending"
    assert decision(client, approval, "deny").status_code == 200


def test_full_http_approval_loop_and_separate_apply(studio, tmp_path):
    client, _, model = studio
    model.side_effect = [
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "function": {
                            "name": "edit_file",
                            "arguments": {
                                "path": "fix.py",
                                "old_text": "result = 1",
                                "new_text": "result = 2",
                            },
                        }
                    }
                ],
            }
        },
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "finish", "arguments": {"status": "done", "summary": "Fixed"}}}
                ],
            }
        },
    ]
    run_id, project = create(client, tmp_path)
    actions = []
    for _ in range(12):
        current = wait_for(
            client, run_id, lambda row: row["approval"] is not None or row["run"]["status"] == "verified"
        )
        if current["run"]["status"] == "verified":
            break
        approval = current["approval"]
        actions.append(approval["action"])
        assert decision(client, approval).status_code == 200
        wait_for(
            client, run_id, lambda row: row["approval"] is None or row["approval"]["id"] != approval["id"]
        )
    assert current["run"]["status"] == "verified", current
    assert len(actions) == 6
    assert model.call_count == 2
    assert (project / "fix.py").read_text() == "result = 1\n"
    patch = client.get(f"/api/v1/runs/{run_id}/patch").json()
    assert "+result = 2" in patch["patch"]
    assert client.post(f"/api/v1/runs/{run_id}/apply").status_code == 202
    pending = wait_for(client, run_id, lambda row: row["approval"] is not None)["approval"]
    assert pending["action"] == "Apply reviewed changes to the original project"
    assert (project / "fix.py").read_text() == "result = 1\n"
    assert decision(client, pending).status_code == 200
    wait_for(client, run_id, lambda row: row["run"]["status"] == "applied")
    assert (project / "fix.py").read_text() == "result = 2\n"


def test_openapi_contract_matches_application(studio):
    _, app, _ = studio
    from local_coder.core.constants import ROOT

    saved = json.loads((ROOT / "openapi/openapi.json").read_text())
    assert saved == app.openapi()
    assert saved["paths"]["/api/v1/runs"]["post"]["security"] == [{"LocalSessionToken": []}]


def test_restart_invalidates_pending_work(tmp_path):
    store = Store(tmp_path / "state.sqlite3")
    store.create("run", {"project_path": "/tmp", "task": "task"})
    store.update("run", status="waiting_approval")
    store.add_approval(
        {"id": "one", "run_id": "run", "action": "edit", "details": {}, "challenge": secrets.token_hex(16)}
    )
    store.recover()
    assert store.get("run")["status"] == "interrupted"
    assert store.approval("one")["status"] == "denied"
