"""The worker publishes one validated plan after a failed publication attempt."""

import asyncio
from contextlib import asynccontextmanager

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.exceptions import ApplicationError

from buddy.goals.workflow import GoalState
from buddy.plans.generation import GenerationClaim, generation_digest
from buddy.plans.service import planning_prompt
from buddy.plans.validation import PlanContext
from buddy.workflows.activities import GoalActivities

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P04-T01")]


@pytest.fixture
def current(workflow_database, workflow_goal):
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0021_plan_generation_claims")
    return workflow_database, workflow_goal


@asynccontextmanager
async def worker(db):
    engine = create_async_engine(db.worker.url(), hide_parameters=True)
    try:
        yield engine, GoalActivities(engine, require_plan_claims=True)
    finally:
        await engine.dispose()


def counts(db, goal):
    with connect(db.admin) as conn:
        return conn.execute(
            """
            SELECT
                (SELECT count(*) FROM model_gateway.model_usage WHERE scope_id=%s AND purpose='plan'),
                (SELECT count(*) FROM plans.plan_revisions WHERE goal_id=%s),
                (SELECT count(*) FROM plans.generation_claims WHERE goal_id=%s AND canonical_plan IS NOT NULL)
            """,
            (goal, goal, goal),
        ).fetchone()


def test_restart_reuses_completed_plan_and_next_revision_infers(current, monkeypatch):
    db, goal = current
    publish = GoalState.publish

    async def interrupted(self, *args, **kwargs):
        assert await asyncio.to_thread(counts, db, goal) == (1, 0, 1)
        raise RuntimeError("fixture interruption before publishing")

    async def scenario():
        async with worker(db) as (_, activities):
            with monkeypatch.context() as patch:
                patch.setattr(GoalState, "publish", interrupted)
                with pytest.raises(RuntimeError, match="fixture interruption"):
                    await activities.load_plan(str(goal))

        async with worker(db) as (_, restarted):
            first = await restarted.load_plan(str(goal))
            assert first.revision == 1
            assert await restarted.load_plan(str(goal)) == first
            assert await asyncio.to_thread(counts, db, goal) == (1, 1, 1)
            assert GoalState.publish is publish
            assert (await restarted.replan(str(goal), 1)).revision == 2
            assert await asyncio.to_thread(counts, db, goal) == (2, 2, 2)

    asyncio.run(scenario())


def test_concurrent_then_unknown_result_never_reinvokes_model(current, monkeypatch):
    db, goal = current

    async def scenario():
        inference_returned = asyncio.Event()
        interrupt = asyncio.Event()

        async with worker(db) as (_, first):
            generate = first.planner.generate

            async def interrupted(**kwargs):
                await generate(**kwargs)
                inference_returned.set()
                await interrupt.wait()
                raise RuntimeError("fixture interruption before durable receipt")

            monkeypatch.setattr(first.planner, "generate", interrupted)
            task = asyncio.create_task(first.load_plan(str(goal)))
            try:
                await asyncio.wait_for(inference_returned.wait(), 5)
                async with worker(db) as (_, concurrent):
                    with pytest.raises(ApplicationError, match="PLAN_GENERATION_UNCONFIRMED"):
                        await concurrent.load_plan(str(goal))
            finally:
                interrupt.set()
                with pytest.raises(RuntimeError, match="fixture interruption"):
                    await task

        async with worker(db) as (_, restarted):
            with pytest.raises(ApplicationError, match="PLAN_GENERATION_UNCONFIRMED"):
                await restarted.load_plan(str(goal))
        assert await asyncio.to_thread(counts, db, goal) == (1, 0, 0)

    asyncio.run(scenario())


def test_changed_generation_input_cannot_replace_claim(current):
    db, goal = current
    ctx = PlanContext(goal, 1, f"fixture:{db.project_a}")
    first = GenerationClaim(db.project_a, ctx, generation_digest(planning_prompt(ctx, "a" * 64)))
    changed = GenerationClaim(db.project_a, ctx, generation_digest(planning_prompt(ctx, "b" * 64)))

    async def scenario():
        async with worker(db) as (engine, _):
            async with engine.begin() as conn:
                assert await first.acquire(conn, None) is None
            async with engine.begin() as conn:
                with pytest.raises(ApplicationError, match="PLAN_GENERATION_INPUT_CHANGED"):
                    await changed.acquire(conn, None)
                original = await first.acquire(conn, None)
                assert original is not None and original.canonical_plan is None

    asyncio.run(scenario())
    assert counts(db, goal) == (0, 0, 0)
    with connect(db.admin) as conn:
        assert conn.execute(
            """
            SELECT has_table_privilege('buddy_gateway','plans.generation_claims','SELECT'),
                   has_table_privilege('buddy_workflow_worker','plans.generation_claims','DELETE'),
                   has_column_privilege(
                       'buddy_workflow_worker','plans.generation_claims','input_digest','UPDATE')
            """
        ).fetchone() == (False, False, False)


def test_current_worker_refuses_unmigrated_fixture(workflow_database, workflow_goal):
    async def scenario():
        async with worker(workflow_database) as (_, service):
            with pytest.raises(ApplicationError, match="PLAN_GENERATION_SCHEMA_REQUIRED"):
                await service.load_plan(str(workflow_goal))

    asyncio.run(scenario())
