"""P12 console projections with real owner scope and no mutation by read/ack."""

import asyncio

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from fastapi.testclient import TestClient
from p05_support import scoped
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.workflows.activities import GoalActivities
from buddy.workflows.contracts import FinishRequest, TaskRequest

pytestmark = [pytest.mark.integration, pytest.mark.security]


def console_database(database):
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0015_owner_console")
    return database


async def run_goal(db, goal, *, finish=False):
    engine = create_async_engine(db.worker.url(), hide_parameters=True)
    try:
        acts = GoalActivities(engine)
        await acts.load_plan(str(goal))
        assert (await acts.run_task(TaskRequest(str(goal), 1, "inspect"))).verified
        if finish:
            assert (await acts.run_task(TaskRequest(str(goal), 1, "verify"))).verified
            assert await acts.finish_goal(FinishRequest(str(goal), 1, "VERIFY")) == "COMPLETED"
    finally:
        await engine.dispose()


@pytest.mark.gate("P12-T02")
def test_timeline_audit_and_learning_alias_show_only_owner_goal(github_database, record_property):
    db = console_database(github_database)
    goal = create_workflow_goal(db)
    asyncio.run(run_goal(db, goal))
    path = f"/api/v1/goals/{goal}/timeline"
    with TestClient(create_app(db.settings, db.gateway)) as api:
        response = api.get(path, **scoped(db))
        assert response.status_code == 200, response.text
        timeline = response.json()
        assert timeline["goal_id"] == str(goal) and timeline["plan_revision"] == 1
        inspect, verify = timeline["items"]
        assert inspect["task_id"] == "inspect"
        assert inspect["status"] == "COMPLETED" and inspect["attempt_count"] == 1
        assert inspect["last_attempt_at"] and inspect["required"]
        assert verify["task_id"] == "verify" and verify["attempt_count"] == 0
        assert verify["last_attempt_at"] is None
        wrong = {**scoped(db, "b"), "params": scoped(db)["params"]}
        for route in (path, "/api/v1/audit", f"/api/v1/goals/{goal}/learning-summary"):
            assert api.get(route, **wrong).status_code == 404
        audit = api.get("/api/v1/audit", **scoped(db))
        assert audit.status_code == 200
        events = audit.json()["items"]
        assert events and all(item["goal_id"] == str(goal) for item in events)
        assert all(
            set(item) == {"id", "goal_id", "event", "result", "occurred_at"} for item in events
        )
        assert api.get("/api/v1/audit", **scoped(db, "b")).json()["items"] == []
        alias = api.get(f"/api/v1/goals/{goal}/learning-summary", **scoped(db))
        legacy = api.get(f"/api/v1/goals/{goal}/learning", **scoped(db))
        assert alias.status_code == legacy.status_code == 200 and alias.json() == legacy.json()
    with (
        connect(db.gateway) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute("SELECT trace_id FROM audit.audit_events")
    record_property("console_audit_raw_trace_visible", False)


@pytest.mark.gate("P12-T12")
def test_notification_read_ack_is_scoped_stable_and_cannot_authorize(
    github_database, record_property
):
    db = console_database(github_database)
    goal = create_workflow_goal(db)
    asyncio.run(run_goal(db, goal, finish=True))

    def authoritative_bits():
        with connect(db.admin) as conn:
            return (
                conn.execute(
                    "SELECT status,version FROM goals.goals WHERE id=%s", (goal,)
                ).fetchone(),
                conn.execute("SELECT count(*) FROM policy.action_proposals").fetchone(),
                conn.execute("SELECT count(*) FROM executor.action_ledger").fetchone(),
            )

    before = authoritative_bits()
    assert before[0][0] == "COMPLETED"
    feed = "/api/v1/notifications"
    with TestClient(create_app(db.settings, db.gateway)) as api:
        response = api.get(feed, **scoped(db))
        assert response.status_code == 200, response.text
        items = response.json()["items"]
        [complete] = [row for row in items if row["subject_kind"] == "completion"]
        assert complete["goal_id"] == str(goal) and complete["priority"] == "P1"
        assert complete["read_at"] is None
        assert "in_app" in complete["channels"]
        endpoint = f"{feed}/{complete['notification_id']}/read"
        assert api.post(endpoint, **scoped(db, "b")).status_code == 404
        first = api.post(endpoint, **scoped(db))
        again = api.post(endpoint, **scoped(db))
        assert first.status_code == again.status_code == 200
        assert first.json() == again.json() and first.json()["read_at"] is not None
        assert (
            next(
                row
                for row in api.get(feed, **scoped(db)).json()["items"]
                if row["notification_id"] == complete["notification_id"]
            )["read_at"]
            == first.json()["read_at"]
        )
    assert authoritative_bits() == before
    record_property("notification_read_changes_to_operational_state", 0)


@pytest.mark.gate("P12-T12")
def test_first_notification_read_is_audited_once_on_the_current_schema(github_database):
    db = console_database(github_database)
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    goal = create_workflow_goal(db)
    asyncio.run(run_goal(db, goal, finish=True))
    feed = "/api/v1/notifications"
    with TestClient(create_app(db.settings, db.gateway)) as api:
        items = api.get(feed, **scoped(db)).json()["items"]
        [complete] = [row for row in items if row["subject_kind"] == "completion"]
        endpoint = f"{feed}/{complete['notification_id']}/read"
        assert api.post(endpoint, **scoped(db, "b")).status_code == 404
        responses = [api.post(endpoint, **scoped(db)) for _ in range(2)]
        assert [r.status_code for r in responses] == [200, 200]
        assert responses[0].json() == responses[1].json()
    with connect(db.admin) as conn:
        assert conn.execute(
            "SELECT actor_id IS NOT NULL, project_id::text, target_id::text, result "
            "FROM audit.audit_events WHERE event='notification_read'"
        ).fetchall() == [(True, complete["project_id"], complete["notification_id"], "allowed")]
