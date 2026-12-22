"""An outage longer than the short retry budgets must delay a goal, never lose or repeat it."""

import asyncio

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import TimeSkipper
from temporalio.worker import Replayer
from test_relay_redrive import stage, state
from test_workflow_history import effects, execution

from buddy.module_events.postgres import STALLED_RETRY_SECONDS, claim_one
from buddy.workflows.activities import GoalActivities
from buddy.workflows.contracts import TaskRequest, TaskResult
from buddy.workflows.goal_workflow import GoalWorkflow
from buddy.workflows.relay import Relay
from buddy.workflows.worker import build_worker

pytestmark = [pytest.mark.integration, pytest.mark.chaos, pytest.mark.gate("P04-T06")]


@pytest.fixture
def recovered(workflow_database, workflow_goal):
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0023_workflow_recovery")
    return workflow_database, workflow_goal


def test_stalled_command_keeps_a_slow_lane_and_never_retries_a_rejection(recovered):
    db, goal = recovered
    key = state(db, goal)[0]

    class Client:
        calls = 0
        online = False

        async def start_workflow(self, *args, **kwargs):
            self.calls += 1
            if not self.online:
                raise ConnectionError
            return type("Handle", (), {"result_run_id": "00000000-0000-4000-8000-000000000001"})

    async def scenario():
        engine = create_async_engine(db.relay.url(), hide_parameters=True)
        client = Client()
        relay = Relay(engine, client)
        try:
            for error in ("CONFLICT", "REJECTED", "TRANSIENT"):
                stage(db, key, 8, error)
                assert await relay.recover_stalled() is None
            assert client.calls == 0
            stage(db, key, 8, "EXHAUSTED")
            assert await relay.deliver_one() is None
            assert await relay.recover_stalled() == "EXHAUSTED"
            # The next slow attempt is minutes away, not a tight loop.
            assert await relay.recover_stalled() is None
            with connect(db.admin) as conn:
                wait = conn.execute(
                    """SELECT extract(epoch FROM retry_at-clock_timestamp())
                       FROM workflow_bridge.deliveries WHERE command_id=%s""",
                    (key,),
                ).fetchone()[0]
            assert STALLED_RETRY_SECONDS - 10 < wait <= STALLED_RETRY_SECONDS
            # Two relays may race, but only one owns an attempt.
            stage(db, key, 9, "EXHAUSTED")
            claims = await asyncio.gather(*(claim_one(engine, stalled=True) for _ in range(4)))
            assert len([c for c in claims if c]) == 1
            stage(db, key, 400, "EXHAUSTED")
            client.online = True
            assert await relay.recover_stalled() == "DELIVERED"
            assert await relay.recover_stalled() is None
            assert state(db, goal)[1:3] == (401, True)
        finally:
            await engine.dispose()

    asyncio.run(scenario())


class Faulty(GoalActivities):
    """Raise the transport failure a lost database gives, for a fixed number of calls."""

    def __init__(self, engine, *, loads=0, tasks=0, error="TRANSIENT"):
        super().__init__(engine)
        self.loads, self.tasks, self.error = loads, tasks, error
        self.load_calls = self.task_calls = 0

    @activity.defn(name="load_plan")
    async def load_plan(self, goal_id: str):
        self.load_calls += 1
        if self.load_calls <= self.loads:
            raise ApplicationError("FIXTURE_LOAD_REFUSED", type=self.error)
        return await super().load_plan(goal_id)

    @activity.defn(name="run_task")
    async def run_task(self, request: TaskRequest) -> TaskResult:
        if request.task_id == "inspect":
            self.task_calls += 1
            if self.task_calls <= self.tasks:
                raise ApplicationError("FIXTURE_STORAGE_UNAVAILABLE", type="TRANSIENT")
        return await super().run_task(request)


# 15 refused loads outlast the first two minutes, so only a slow-lane START confirms the run.
@pytest.mark.parametrize(
    "fault",
    [{"loads": 7}, {"tasks": 6}, {"loads": 15, "error": "START_NOT_CONFIRMED"}],
    ids=["plan-load", "task-claim", "late-start-binding"],
)
def test_goal_completes_after_an_outage_longer_than_three_tries(
    recovered, temporal_address, fault, record_property
):
    db, goal = recovered

    async def scenario():
        async with execution(db, temporal_address, goal) as (relay, engine, (handle,)):
            activities = Faulty(engine, **fault)
            async with build_worker(relay.client, activities, task_queue=relay.task_queue):
                await TimeSkipper(relay.client).fast_forward(handle)
                assert await handle.result() == "COMPLETED"
                history = await handle.fetch_history()
                assert (
                    await Replayer(workflows=[GoalWorkflow]).replay_workflow(history)
                ).replay_failure is None
        assert len(effects(db, goal)) == 2
        with connect(db.admin) as conn:
            attempts = conn.execute(
                "SELECT task_id,attempt_no,status FROM tasks.task_attempts ORDER BY 1,2"
            ).fetchall()
        # Deliveries that never reached storage do not count as task attempts.
        assert [(row[0], row[2]) for row in attempts] == [
            ("inspect", "COMPLETED"),
            ("verify", "COMPLETED"),
        ]
        record_property("task_attempts", str(attempts))

    asyncio.run(scenario())
