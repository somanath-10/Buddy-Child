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


@pytest.mark.gate("P04-T06")
def test_current_commit_denies_unrunnable_drafts_without_freezing_or_starting(
    workflow_database: WorkflowTestDatabase,
):
    wdb = workflow_database
    project = str(wdb.project_a)
    options = {"project_id": project}
    auth = workflow_auth(wdb)
    with TestClient(create_app(wdb.settings, wdb.gateway), headers=auth) as client:
        listed = client.get("/api/v1/goal-commit-options", params=options)
        assert listed.status_code == 200
        assert listed.json() == {
            "project_id": project,
            "intent": "review_repository",
            "targets": ["demo", "demo-a"],
            "criteria": [
                "Review the scoped repository",
                "manifest_present",
                "artifact_hash_verified",
            ],
        }
        assert (
            client.get(
                "/api/v1/goal-commit-options", params=options, headers=workflow_auth(wdb, "b")
            ).status_code
            == 404
        )

        start = client.post(
            "/api/v1/intent-drafts",
            json={**options, "owner_words": "Review my demo repo, do not deploy."},
        )
        assert start.status_code == 201
        draft = start.json()
        draft_url = f"/api/v1/intent-drafts/{draft['id']}"
        for intent, target, criteria, error in (
            ("explain", "demo", ["manifest_present"], "GOAL_INTENT_UNSUPPORTED"),
            ("review_repository", "demo", [], "GOAL_CRITERIA_UNSUPPORTED"),
            ("review_repository", "demo", ["custom check"], "GOAL_CRITERIA_UNSUPPORTED"),
            (
                "review_repository",
                "demo",
                ["tests_pass", "manifest_present"],
                "GOAL_CRITERIA_UNSUPPORTED",
            ),
            ("review_repository", "demo", ["tests_pass"], "GOAL_RUNTIME_UNAVAILABLE"),
        ):
            edited = client.patch(
                draft_url,
                params=options,
                json={
                    "expected_version": draft["version"],
                    "intent": intent,
                    "target": target,
                    "criteria": criteria,
                },
            )
            assert edited.status_code == 200
            draft = edited.json()
            assert draft["status"] == "DRAFT"
            command = {**options, "draft_id": draft["id"], "expected_version": draft["version"]}
            blocked = client.post(
                "/api/v1/goals", headers={"Idempotency-Key": str(uuid4())}, json=command
            )
            assert blocked.status_code == 409 and blocked.json()["code"] == error
            assert client.get(draft_url, params=options).json() == draft

        with connect(wdb.admin) as conn:
            assert conn.execute("""
                SELECT (SELECT count(*) FROM goals.goals),
                       (SELECT count(*) FROM goals.commit_keys),
                       (SELECT count(*) FROM workflow_bridge.command_outbox)
                """).fetchone() == (0, 0, 0)

        repaired = client.patch(
            draft_url,
            params=options,
            json={
                "expected_version": draft["version"],
                "intent": "review_repository",
                "target": "DEMO",
                "criteria": ["manifest_present"],
            },
        )
        assert repaired.status_code == 200
        command = {
            **options,
            "draft_id": draft["id"],
            "expected_version": repaired.json()["version"],
        }
        commit_headers = {"Idempotency-Key": str(uuid4())}
        committed = client.post("/api/v1/goals", headers=commit_headers, json=command)
        assert committed.status_code == 202
        replay = client.post("/api/v1/goals", headers=commit_headers, json=command)
        assert replay.status_code == 202 and replay.json() == committed.json()

    with connect(wdb.admin) as conn:
        assert conn.execute("""
            SELECT (SELECT count(*) FROM goals.goals),
                   (SELECT count(*) FROM goals.commit_keys),
                   (SELECT count(*) FROM workflow_bridge.command_outbox)
            """).fetchone() == (1, 1, 1)


def test_isolated_goal_capability_cannot_be_enabled_on_a_regular_gateway():
    with pytest.raises(ValueError, match="disposable test fixture"):
        create_app(allow_isolated_goals=True)


@pytest.mark.gate("P04-T03")
def test_historical_plan_route_checks_goal_state_and_keeps_outages_retryable(
    workflow_database: WorkflowTestDatabase, monkeypatch
):
    from buddy.plans.service import Planner
    from buddy.plans.validation import PlanRejected

    wdb = workflow_database
    project = str(wdb.project_a)
    auth = workflow_auth(wdb)

    def plan(client, goal):
        return client.post(
            f"/api/v1/goals/{goal}/plan", params={"project_id": project}, headers=auth
        )

    with TestClient(create_app(wdb.settings, wdb.gateway, fixture_surface="p03")) as client:
        goals = []
        for _ in range(2):
            draft = client.post(
                "/api/v1/intent-drafts",
                headers=auth,
                json={"project_id": project, "owner_words": "Review my demo repo, do not deploy."},
            )
            payload = {"project_id": project, "draft_id": draft.json()["id"], "expected_version": 1}
            commit = client.post(
                "/api/v1/goals", json=payload, headers={**auth, "Idempotency-Key": str(uuid4())}
            )
            goals.append(commit.json()["goal_id"])
        moved, waiting = goals
        with connect(wdb.admin) as db:
            db.execute(
                "UPDATE goals.goals SET status='PLANNING', version=version+1 WHERE id=%s", (moved,)
            )
        refused = plan(client, moved)
        assert refused.status_code == 409 and refused.json()["code"] == "PLAN_GOAL_STATE"

        async def unavailable(self, **kwargs):
            raise PlanRejected("MODEL_TIMEOUT")

        monkeypatch.setattr(Planner, "generate", unavailable)
        outage = plan(client, waiting)
        assert outage.status_code == 503 and outage.json()["code"] == "MODEL_TIMEOUT"
        monkeypatch.undo()
        assert plan(client, waiting).json()["status"] == "VALIDATED"
    with connect(wdb.admin) as db:
        assert db.execute(
            "SELECT goal_id::text FROM plans.plan_revisions ORDER BY goal_id"
        ).fetchall() == [(waiting,)]
