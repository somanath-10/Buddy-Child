"""Exercise all three policy readers under the actual disposable PostgreSQL roles."""

import asyncio
from contextlib import AsyncExitStack

import pytest
from conftest import connect, create_workflow_goal, workflow_auth
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.goals.workflow import locked_goal
from buddy.owner_decisions.repository import create_question
from buddy.policy.canonical import Action, FakePublish
from buddy.policy.engine import Outcome, evaluate, fixture_action_id, load_context
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import TaskRequest

pytestmark = [pytest.mark.integration, pytest.mark.security]


@pytest.mark.gate("P05-T01")
@pytest.mark.gate("P05-T08")
@pytest.mark.gate("P05-T12")
def test_p05_fresh_database_scope_and_proof_chain(action_database, record_property):
    db = action_database
    review_only, goal, limited = (create_workflow_goal(db) for _ in range(3))

    async def scenario():
        async with AsyncExitStack() as stack:
            worker, gateway, executor = [
                create_async_engine(role.url(), hide_parameters=True)
                for role in (db.worker, db.gateway, db.executor)
            ]
            for engine in (worker, gateway, executor):
                stack.push_async_callback(engine.dispose)

            async def proposed(key, enabled):
                activities = GoalActivities(worker, fixture=FixtureBehavior(fake_publish=enabled))
                await activities.load_plan(str(key))
                for name in ("inspect", "verify"):
                    assert (await activities.run_task(TaskRequest(str(key), 1, name))).verified
                with connect(db.admin) as admin:
                    actor, digest = admin.execute(
                        """
                        SELECT g.actor_id, r.evidence_digest FROM goals.goals g
                        JOIN tasks.task_results r ON r.goal_id=g.id AND r.task_id='verify'
                        WHERE g.id=%s
                    """,
                        (key,),
                    ).fetchone()
                return Action(
                    schema_version=2,
                    goal_id=str(key),
                    plan_revision=1,
                    task_id="verify",
                    project_id=str(db.project_a),
                    actor_scope_id=str(actor),
                    action_id=str(fixture_action_id(key, 1)),
                    payload=FakePublish(
                        operation="fake_publish", target_id="demo-a", artifact_sha256=digest
                    ),
                )

            async def outcome(engine, action):
                async with engine.begin() as conn:
                    ctx = await load_context(conn, action)
                    return evaluate(action, ctx, policy_version=1).outcome

            unrequested = await proposed(review_only, False)
            assert await outcome(worker, unrequested) is Outcome.DENY
            restricted = await proposed(limited, True)
            async with locked_goal(worker, str(limited)) as state:
                question = await create_question(
                    state.conn, project_id=db.project_a, goal_id=limited, plan_revision=1
                )
                await state.move("WAITING_OWNER")
            assert await outcome(executor, restricted) is Outcome.DENY
            with TestClient(create_app(db.settings, db.gateway)) as client:
                answer = client.post(
                    f"/api/v1/questions/{question.id}/answer",
                    params={"project_id": str(db.project_a)},
                    headers={**workflow_auth(db), "Idempotency-Key": "review-only"},
                    json={
                        "expected_version": question.version,
                        "decision_digest": question.decision_digest,
                        "response_kind": "choice",
                        "choice_id": "review_only",
                    },
                )
                assert answer.status_code == 202
            assert await outcome(executor, restricted) is Outcome.DENY
            action = await proposed(goal, True)
            for engine in (worker, gateway, executor):
                assert await outcome(engine, action) is Outcome.NEEDS_APPROVAL
            foreign = action.model_copy(update={"project_id": str(db.project_b)})
            assert await outcome(executor, foreign) is Outcome.DENY
            wrong = action.payload.model_copy(update={"artifact_sha256": "b" * 64})
            assert (
                await outcome(gateway, action.model_copy(update={"payload": wrong})) is Outcome.DENY
            )

            with connect(db.admin, autocommit=True) as admin:
                # The final reviewer row remains unmodified; expiring an upstream proof
                # alone must invalidate the action before it reaches the provider.
                admin.execute(
                    """
                    UPDATE tasks.task_results SET valid_until=clock_timestamp()
                    WHERE goal_id=%s AND task_id='inspect'
                """,
                    (goal,),
                )
                assert await outcome(executor, action) is Outcome.DENY
                admin.execute(
                    "UPDATE identity.memberships SET active=false WHERE project_id=%s",
                    (db.project_a,),
                )
                async with gateway.begin() as conn:
                    assert await load_context(conn, action) is None
                assert admin.execute("SELECT count(*) FROM fake_provider.effects").fetchone() == (
                    0,
                )

    asyncio.run(scenario())
    record_property("operational_read_roles", 3)
    record_property("provider_writes", 0)
