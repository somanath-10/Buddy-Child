"""A goal that runs out of time ends FAILED with its own audit event, never as an owner cancel."""

import asyncio

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, workflow_auth
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.goals.workflow import locked_goal
from buddy.owner_decisions.repository import create_question
from buddy.workflows.activities import GoalActivities
from buddy.workflows.contracts import FinishRequest

pytestmark = [pytest.mark.integration, pytest.mark.gate("P04-T06")]


@pytest.fixture
def waiting(workflow_database, workflow_goal):
    """A planned goal waiting on an open owner question, on the newest schema."""
    db, goal = workflow_database, workflow_goal
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")

    async def prepare():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            await GoalActivities(engine).load_plan(str(goal))
            async with locked_goal(engine, str(goal)) as state:
                await create_question(
                    state.conn, project_id=db.project_a, goal_id=goal, plan_revision=1
                )
                await state.move("WAITING_OWNER")
        finally:
            await engine.dispose()

    asyncio.run(prepare())
    return db, goal


def finish(db, goal, reason):
    async def run():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            return await GoalActivities(engine).finish_goal(FinishRequest(str(goal), 1, reason))
        finally:
            await engine.dispose()

    return asyncio.run(run())


def facts(db, goal):
    with connect(db.admin) as conn:
        status = conn.execute("SELECT status FROM goals.goals WHERE id=%s", (goal,)).fetchone()
        questions = conn.execute(
            "SELECT state FROM owner_decisions.questions WHERE goal_id=%s", (goal,)
        ).fetchall()
        events = conn.execute(
            """SELECT event FROM audit.audit_events
               WHERE target_id=%s AND event IN ('goal_limit_reached','goal_cancel_requested')""",
            (goal,),
        ).fetchall()
    return status[0], questions, events


def test_goal_limit_closes_the_question_and_fails_with_its_own_event(waiting):
    db, goal = waiting
    assert finish(db, goal, "GOAL_LIMIT") == "FAILED"
    assert facts(db, goal) == ("FAILED", [("CANCELLED",)], [("goal_limit_reached",)])
    # A retried finish is idempotent and records nothing more.
    assert finish(db, goal, "GOAL_LIMIT") == "FAILED"
    assert facts(db, goal)[2] == [("goal_limit_reached",)]
    # The owner's audit page names the reason beside the state changes.
    with TestClient(create_app(db.settings, db.gateway)) as client:
        page = client.get(
            "/api/v1/audit",
            headers=workflow_auth(db, "a"),
            params={"project_id": str(db.project_a)},
        )
    assert page.status_code == 200, page.text
    events = [item["event"] for item in page.json()["items"] if item["goal_id"] == str(goal)]
    assert events.count("goal_limit_reached") == 1
    assert "goal_state_changed" in events


def test_owner_cancel_before_the_limit_still_ends_cancelled(waiting):
    db, goal = waiting
    base, project = f"/api/v1/goals/{goal}", {"project_id": str(db.project_a)}
    with TestClient(create_app(db.settings, db.gateway)) as client:
        before = client.get(base + "/workflow", params=project, headers=workflow_auth(db, "a"))
        response = client.post(
            base + "/cancel",
            params=project,
            headers=workflow_auth(db, "a"),
            json={"expected_version": before.json()["version"]},
        )
    assert response.status_code == 202, response.text
    assert finish(db, goal, "GOAL_LIMIT") == "CANCELLED"
    status, questions, events = facts(db, goal)
    assert (status, questions) == ("CANCELLED", [("CANCELLED",)])
    assert ("goal_limit_reached",) not in events
