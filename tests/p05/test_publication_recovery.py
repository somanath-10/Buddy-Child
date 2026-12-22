"""Contention, an absent Executor or a lost projection delay an approved send, never repeat it."""

import asyncio
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from p05.test_workflow_publication import decide_by_api, query, waiting
from security.test_executor_concurrency import Counted
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio import activity
from temporalio.client import Client
from temporalio.exceptions import ApplicationError
from temporalio.testing import TimeSkipper
from temporalio.worker import Replayer

from buddy.module_events.postgres import claim_one, finish_claim
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import ActionRef
from buddy.workflows.goal_workflow import GoalWorkflow
from buddy.workflows.relay import Relay, workflow_id
from buddy.workflows.worker import build_worker
from executor.service import Executor
from executor.worker import build_worker as build_executor
from integrations.fake_provider import FakeMode, ProviderResult, ProviderState

pytestmark = [pytest.mark.integration, pytest.mark.chaos, pytest.mark.gate("P05-T05")]


class Unavailable(Executor):
    """Fail before touching the ledger, as a stopped Executor would."""

    offline = 0

    async def execute(self, action_id):
        if self.offline:
            self.offline -= 1
            raise OSError("fixture executor offline")
        return await super().execute(action_id)


class BlindProjection(GoalActivities):
    failures = 0

    @activity.defn(name="record_uncertainty")
    async def record_uncertainty(self, request: ActionRef) -> None:
        type(self).failures += 1
        raise ApplicationError("FIXTURE_STORAGE_UNAVAILABLE", type="TRANSIENT")


@asynccontextmanager
async def running(db, address, goals, provider, *, activities=GoalActivities, offline=0):
    queue = f"p05-recovery-{uuid4()}"
    client = await Client.connect(address, identity="fixture-p05-recovery")
    engines = [
        create_async_engine(role.url(), hide_parameters=True)
        for role in (db.worker, db.relay, db.executor)
    ]
    core, bridge, private = engines
    relay = Relay(bridge, client, queue)
    executor = Unavailable(private, provider)
    executor.offline = offline
    work = activities(core, fixture=FixtureBehavior(fake_publish=True))
    try:
        async with (
            asyncio.timeout(50),
            build_executor(client, executor),
            build_worker(client, work, task_queue=queue),
        ):
            handles = []
            for goal in goals:
                assert await relay.deliver_one() == "DELIVERED"
                handles.append(client.get_workflow_handle(workflow_id(goal)))
            yield relay, handles
    finally:
        for engine in engines:
            await engine.dispose()


async def approved(db, relay, handle):
    action = UUID((await waiting(handle, "ACTION_APPROVAL"))["action_id"])
    await asyncio.to_thread(decide_by_api, db, action)
    assert await relay.deliver_one() == "DELIVERED"
    return action


async def completes(relay, handle):
    await TimeSkipper(relay.client).fast_forward(handle)
    assert await handle.result() == "COMPLETED"
    history = await handle.fetch_history()
    replayed = await Replayer(workflows=[GoalWorkflow]).replay_workflow(history)
    assert replayed.replay_failure is None


def test_executor_that_never_took_the_action_is_asked_again(action_database, temporal_address):
    db = action_database
    provider = Counted(db)
    goal = create_workflow_goal(db)

    async def scenario():
        async with running(db, temporal_address, [goal], provider, offline=2) as (relay, (handle,)):
            action = await approved(db, relay, handle)
            await completes(relay, handle)
            assert [args[0] for args in provider.sends] == [action]

    asyncio.run(scenario())
    assert query(db, "SELECT count(*) FROM fake_provider.effects") == [(1,)]
    assert query(db, "SELECT state,attempt_no FROM executor.action_ledger") == [("SUCCEEDED", 1)]


def test_lost_uncertainty_projection_still_reconciles(action_database, temporal_address):
    db = action_database
    provider = Counted(db, FakeMode.COMMIT_THEN_TIMEOUT)
    goal = create_workflow_goal(db)

    async def scenario():
        async with running(db, temporal_address, [goal], provider, activities=BlindProjection) as (
            relay,
            (handle,),
        ):
            await approved(db, relay, handle)
            await completes(relay, handle)

    asyncio.run(scenario())
    assert BlindProjection.failures == 3
    assert len(provider.sends) == len(provider.reads) == 1
    assert query(db, "SELECT count(*) FROM fake_provider.effects") == [(1,)]


def test_second_goal_waits_for_a_held_target_then_sends_once(action_database, temporal_address):
    db = action_database
    held = asyncio.Event()

    class LostFirstReply(Counted):
        """Keep the first effect unresolved until the second goal has been turned away."""

        async def execute(self, *args):
            result = await super().execute(*args)
            return result if len(self.sends) > 1 else ProviderResult(ProviderState.UNKNOWN)

        async def reconcile(self, *args):
            await held.wait()
            return await super().reconcile(*args)

    provider = LostFirstReply(db)
    goals = [create_workflow_goal(db) for _ in range(2)]

    async def scenario():
        async with running(db, temporal_address, goals, provider) as (relay, handles):
            by_goal = {str(goal): handle for goal, handle in zip(goals, handles, strict=True)}
            first, second = by_goal.values()
            for handle in (first, second):
                await waiting(handle, "ACTION_APPROVAL")
            one = await approved(db, relay, first)
            while not provider.sends:
                await asyncio.sleep(0.05)
            two = await approved(db, relay, second)
            await asyncio.sleep(1)
            assert [args[0] for args in provider.sends] == [one]
            assert (await second.query("snapshot"))["phase"] == "EXECUTING"
            held.set()
            await completes(relay, first)
            await completes(relay, second)
            assert [args[0] for args in provider.sends] == [one, two]

    asyncio.run(scenario())
    assert query(db, "SELECT count(*) FROM fake_provider.effects") == [(2,)]


@pytest.mark.security
def test_external_termination_closes_open_work_but_keeps_sent_evidence(action_database):
    from p05_support import advance

    db = action_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0023_workflow_recovery")
    goal = create_workflow_goal(db)
    run = str(uuid4())

    async def start():
        bridge = create_async_engine(db.relay.url(), hide_parameters=True)
        try:
            claim = await claim_one(bridge)
            assert await finish_claim(bridge, claim, run_id=run)
            return claim.command_id
        finally:
            await bridge.dispose()

    key = asyncio.run(start())
    assert asyncio.run(advance(db, goal, prepare=True)).wait_reason == "ACTION_APPROVAL"
    with connect(db.relay) as conn:
        assert conn.execute(
            "SELECT workflow_bridge.require_review(%s,%s,%s,'TERMINATED')", (goal, run, key)
        ).fetchone() == (True,)
        # Terminal once; a repeated observation closes and audits nothing more.
        assert conn.execute(
            "SELECT workflow_bridge.require_review(%s,%s,%s,'TERMINATED')", (goal, run, key)
        ).fetchone() == (False,)
    assert query(db, "SELECT status FROM goals.goals") == [("REQUIRES_REVIEW",)]
    assert query(db, "SELECT state FROM policy.action_proposals") == [("INVALIDATED",)]
    assert query(db, "SELECT DISTINCT status FROM tasks.tasks") == [("COMPLETED",)]
    assert query(
        db,
        "SELECT event,result FROM audit.audit_events WHERE result IN ('quarantined','denied')"
        " AND event IN ('goal_finalization_unconfirmed','action_invalidated') ORDER BY event",
    ) == [("action_invalidated", "denied"), ("goal_finalization_unconfirmed", "quarantined")]
