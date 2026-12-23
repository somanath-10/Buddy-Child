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
from buddy.plans.validation import PlanContext, PlanRejected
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


@pytest.fixture
def recoverable(current):
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0023_workflow_recovery")
    return current


def age_claim(db):
    with connect(db.admin) as conn:
        conn.execute("UPDATE plans.generation_claims SET claimed_at=now()-interval '11 minutes'")


def claim_state(db):
    with connect(db.admin) as conn:
        return conn.execute(
            "SELECT generation_no,failure_code,canonical_plan IS NOT NULL FROM plans.generation_claims"
        ).fetchone()


def test_abandoned_claim_is_taken_over_once_after_its_lease(recoverable, monkeypatch):
    db, goal = recoverable

    async def lost(**_kwargs):
        raise RuntimeError("fixture worker loss")

    async def scenario():
        async with worker(db) as (_, service):
            generate = service.planner.generate
            monkeypatch.setattr(service.planner, "generate", lost)
            with pytest.raises(RuntimeError, match="worker loss"):
                await service.load_plan(str(goal))
            monkeypatch.setattr(service.planner, "generate", generate)
            # Inside the lease the first worker might still be running.
            with pytest.raises(ApplicationError, match="PLAN_GENERATION_UNCONFIRMED") as waiting:
                await service.load_plan(str(goal))
            assert not waiting.value.non_retryable
            age_claim(db)
            assert (await service.load_plan(str(goal))).revision == 1
        assert claim_state(db) == (2, None, True)

    asyncio.run(scenario())


def test_second_abandoned_claim_stops_for_good(recoverable, monkeypatch):
    db, goal = recoverable
    calls = 0

    async def lost(**_kwargs):
        nonlocal calls
        calls += 1
        raise RuntimeError("fixture worker loss")

    async def scenario():
        async with worker(db) as (_, service):
            monkeypatch.setattr(service.planner, "generate", lost)
            for _ in range(2):
                with pytest.raises(RuntimeError, match="worker loss"):
                    await service.load_plan(str(goal))
                age_claim(db)
            with pytest.raises(ApplicationError, match="PLAN_GENERATION_UNCONFIRMED") as final:
                await service.load_plan(str(goal))
            assert final.value.non_retryable

    asyncio.run(scenario())
    assert calls == 2 and claim_state(db)[0] == 2


def test_overtaken_worker_cannot_settle(recoverable):
    db, goal = recoverable
    ctx = PlanContext(goal, 1, f"fixture:{db.project_a}")
    digest = generation_digest(planning_prompt(ctx, "a" * 64))

    async def scenario():
        async with worker(db) as (engine, _):
            slow, fresh = (GenerationClaim(db.project_a, ctx, digest) for _ in range(2))
            async with engine.begin() as conn:
                assert await slow.acquire(conn, None, recoverable=True) is None
            age_claim(db)
            async with engine.begin() as conn:
                assert await fresh.acquire(conn, None, recoverable=True) is None
            assert (slow.generation, fresh.generation) == (1, 2)
            with pytest.raises(ApplicationError, match="PLAN_GENERATION_RECEIPT_LOST"):
                await slow.settle(engine, canonical_plan='{"stale":true}')
            await fresh.settle(engine, failure_code="MODEL_OUTPUT_INVALID")
            # A lost COMMIT reply is confirmed by reading back the same receipt.
            await fresh.settle(engine, failure_code="MODEL_OUTPUT_INVALID")

    asyncio.run(scenario())
    assert claim_state(db) == (2, "MODEL_OUTPUT_INVALID", False)


@pytest.mark.parametrize(
    ("code", "tries", "last"),
    [
        ("MODEL_CAPACITY_BUSY", 5, "TRANSIENT"),
        ("MODEL_TIMEOUT", 2, "INVALID"),
        ("MODEL_RESERVATION_EXPIRED", 2, "INVALID"),
    ],
)
def test_passing_model_faults_are_bounded(recoverable, monkeypatch, code, tries, last):
    db, goal = recoverable
    calls = 0

    async def fault(**_kwargs):
        nonlocal calls
        calls += 1
        raise PlanRejected(code)

    async def scenario():
        async with worker(db) as (_, service):
            generate = service.planner.generate
            monkeypatch.setattr(service.planner, "generate", fault)
            for attempt in range(tries):
                with pytest.raises(ApplicationError, match=code) as raised:
                    await service.load_plan(str(goal))
                expected = last if attempt == tries - 1 else "TRANSIENT"
                assert raised.value.type == expected
            assert calls == tries
            monkeypatch.setattr(service.planner, "generate", generate)
            if last == "TRANSIENT":  # Nothing was dispatched, so nothing was spent.
                assert (await service.load_plan(str(goal))).revision == 1
            else:
                with pytest.raises(ApplicationError, match=code):
                    await service.load_plan(str(goal))
                assert calls == tries

    asyncio.run(scenario())


def test_claims_and_draft_keys_enforce_row_security(current):
    """0019 and 0021 tables carry role policies like their siblings (review finding I-M6)."""
    db, goal = current
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")

    async def scenario():
        async with worker(db) as (_, service):
            assert (await service.load_plan(str(goal))).revision == 1

    asyncio.run(scenario())
    with connect(db.admin) as conn:
        assert conn.execute(
            """
            SELECT relname, relrowsecurity FROM pg_class
            WHERE oid IN ('conversation.draft_request_keys'::regclass,
                          'plans.generation_claims'::regclass) ORDER BY relname
            """
        ).fetchall() == [("draft_request_keys", True), ("generation_claims", True)]
        visible = "SELECT count(*) FROM plans.generation_claims WHERE goal_id=%s"
        conn.execute("SET ROLE buddy_workflow_worker")
        assert conn.execute(visible, (goal,)).fetchone() == (1,)
        conn.execute("RESET ROLE")
        # A goal the worker no longer manages hides its claim from the worker.
        conn.execute("DELETE FROM workflow_bridge.deliveries WHERE goal_id=%s", (goal,))
        conn.execute("SET ROLE buddy_workflow_worker")
        assert conn.execute(visible, (goal,)).fetchone() == (0,)
