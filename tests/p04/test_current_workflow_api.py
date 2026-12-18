from uuid import uuid4

import pytest
from conftest import WorkflowTestDatabase, connect, workflow_auth
from fastapi.testclient import TestClient

from buddy.gateway.app import create_app

pytestmark = [pytest.mark.integration, pytest.mark.security]


@pytest.mark.gate("P04-T06")
def test_current_commit_atomically_creates_one_start_and_does_not_backfill(
    workflow_database: WorkflowTestDatabase, record_property
):
    wdb = workflow_database
    project = str(wdb.project_a)

    def commit(client, key):
        auth = workflow_auth(wdb)
        draft = client.post(
            "/api/v1/intent-drafts",
            headers=auth,
            json={"project_id": project, "owner_words": "Review my demo repo, do not deploy."},
        )
        assert draft.status_code == 201
        payload = {"project_id": project, "draft_id": draft.json()["id"], "expected_version": 1}
        first = client.post("/api/v1/goals", json=payload, headers={**auth, "Idempotency-Key": key})
        assert first.status_code == 202
        retry = client.post("/api/v1/goals", json=payload, headers={**auth, "Idempotency-Key": key})
        assert retry.status_code == 202 and retry.json() == first.json()
        return first.json()["goal_id"]

    with TestClient(create_app(wdb.settings, wdb.gateway, fixture_surface="p03")) as historical:
        old = commit(historical, str(uuid4()))
    with TestClient(create_app(wdb.settings, wdb.gateway)) as live:
        current = commit(live, str(uuid4()))
        assert (
            live.post(
                f"/api/v1/goals/{current}/plan",
                params={"project_id": project},
                headers=workflow_auth(wdb),
            ).status_code
            == 404
        )
    with connect(wdb.admin) as db:
        starts = db.execute(
            "SELECT subject_ref::text FROM workflow_bridge.command_outbox WHERE kind='workflow.start'"
        ).fetchall()
        assert starts == [(current,)] and current != old
        assert db.execute("SELECT count(*) FROM goals.goals").fetchone() == (2,)
    record_property("atomic_new_goal_start_count", 1)
    record_property("start_backfill_count", 0)


@pytest.mark.gate("P04-T04")
def test_cancel_is_scoped_idempotent_and_snapshot_survives_api_restart(
    workflow_database: WorkflowTestDatabase, workflow_goal, record_property
):
    wdb = workflow_database
    project = {"project_id": str(wdb.project_a)}
    headers = workflow_auth(wdb)
    base = f"/api/v1/goals/{workflow_goal}"
    with TestClient(create_app(wdb.settings, wdb.gateway)) as client:
        before = client.get(base + "/workflow", params=project, headers=headers)
        assert before.status_code == 200 and before.json()["status"] == "COMMITTED"
        cmd = {"expected_version": before.json()["version"]}
        foreign = client.post(
            base + "/cancel", params=project, headers=workflow_auth(wdb, "b"), json=cmd
        )
        assert foreign.status_code == 404
        stale = client.post(
            base + "/cancel",
            params=project,
            headers=headers,
            json={"expected_version": cmd["expected_version"] + 5},
        )
        assert stale.status_code == 409
        accepted = client.post(base + "/cancel", params=project, headers=headers, json=cmd)
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["status"] == "CANCEL_REQUESTED"
        retried = client.post(base + "/cancel", params=project, headers=headers, json=cmd)
        assert retried.status_code == 202 and retried.json() == accepted.json()
    with TestClient(create_app(wdb.settings, wdb.gateway)) as restarted:
        snap = restarted.get(base + "/workflow", params=project, headers=headers)
        assert snap.status_code == 200
        assert snap.json()["status"] == "CANCEL_REQUESTED"
        assert snap.json()["version"] == accepted.json()["version"]
        assert snap.json()["updated_at"] >= before.json()["updated_at"]
    with connect(wdb.admin) as db:
        assert db.execute("SELECT count(*) FROM workflow_bridge.command_outbox").fetchone() == (2,)
        assert db.execute(
            "SELECT count(*) FROM audit.audit_events WHERE event='goal_cancel_requested'"
        ).fetchone() == (1,)
    record_property("durable_start_and_cancel_count", 2)
    record_property("persisted_cancel_state_after_app_restart", "CANCEL_REQUESTED")
