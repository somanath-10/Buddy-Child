"""Use disposable Temporal, real owner commits and PostgreSQL; never a mock scheduler."""

import asyncio
import signal
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal, workflow_auth
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import TimeSkipper
from temporalio.worker import Replayer

from buddy.gateway.app import create_app
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import (
    COMMAND_SIGNAL,
    FINALIZATION_MEMO,
    FINALIZATION_UNCONFIRMED,
    FinishRequest,
    PlanSnapshot,
)
from buddy.workflows.goal_workflow import GoalWorkflow
from buddy.workflows.reconcile import FinalizationReconciler
from buddy.workflows.relay import Relay, workflow_id
from buddy.workflows.worker import build_worker

pytestmark = pytest.mark.integration


@asynccontextmanager
async def execution(db, address, *goals):
    client = await Client.connect(address, identity="p04-history-test")
    queue = f"buddy-history-{uuid4()}"
    bridge = create_async_engine(db.relay.url(), hide_parameters=True)
    engine = create_async_engine(db.worker.url(), hide_parameters=True)
    relay = Relay(bridge, client, queue)
    try:
        async with asyncio.timeout(55):
            for _ in goals:
                assert await relay.deliver_one() == "DELIVERED"
            handles = [client.get_workflow_handle(workflow_id(goal)) for goal in goals]
            yield relay, engine, handles
    finally:
        await engine.dispose()
        await bridge.dispose()


@asynccontextmanager
async def process(settings, address, queue, *, interrupt):
    command = (
        [str(Path(__file__).with_name("_pause_worker.py"))]
        if interrupt
        else ["-m", "buddy.workflows.worker"]
    )
    # Do not pass through any administrative DB credentials or fixture signing keys.
    env = {
        "BUDDY_ENV": "test",
        "BUDDY_DB_HOST": settings.host,
        "BUDDY_DB_PORT": str(settings.port),
        "BUDDY_DB_NAME": settings.name,
        "BUDDY_DB_USER": settings.user,
        "BUDDY_DB_PASSWORD": settings.password.get_secret_value(),
        "BUDDY_TEMPORAL_ADDRESS": address,
        "BUDDY_TEMPORAL_TASK_QUEUE": queue,
    }
    child = await asyncio.create_subprocess_exec(sys.executable, "-B", *command, env=env)
    try:
        yield child
    finally:
        if child.returncode is None:
            child.terminate()
            try:
                await asyncio.wait_for(child.wait(), 15)
            except TimeoutError:
                child.kill()
                await child.wait()
                raise


def effects(db, goal):
    with connect(db.admin) as conn:
        return conn.execute(
            """SELECT task_id,logical_work_id,id,attempt_id,evidence_digest
               FROM tasks.task_results WHERE goal_id=%s AND verified ORDER BY task_id""",
            (goal,),
        ).fetchall()


def scheduled(history):
    return [
        e.activity_task_scheduled_event_attributes.activity_id
        for e in history.events
        if e.HasField("activity_task_scheduled_event_attributes")
        and e.activity_task_scheduled_event_attributes.activity_type.name == "run_task"
    ]


@pytest.mark.chaos
@pytest.mark.gate("P04-T01")
@pytest.mark.gate("P04-T02")
@pytest.mark.gate("P04-T06")
@pytest.mark.gate("P13-T06")
@pytest.mark.gate("P13-T03")
def test_worker_killed_after_commit_before_ack(
    workflow_database, workflow_goal, temporal_address, record_property
):
    db, goal = workflow_database, workflow_goal
    # This case launches the current worker service, which requires durable
    # model claims. Other historical P04 cases retain their fixed schemas.
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0021_plan_generation_claims")

    async def scenario():
        async with execution(db, temporal_address, goal) as (relay, _, (handle,)):
            run_id = (await handle.describe()).run_id
            async with process(
                db.worker, temporal_address, relay.task_queue, interrupt=True
            ) as old:
                while len(before := effects(db, goal)) != 2:
                    assert old.returncode is None
                    await asyncio.sleep(0.1)
                info = await handle.describe()
                assert info.run_id == run_id
                assert [p.activity_id for p in info.raw_description.pending_activities] == [
                    "r1:verify"
                ]
                old.kill()
                assert await old.wait() == -signal.SIGKILL
            async with process(db.worker, temporal_address, relay.task_queue, interrupt=False):
                assert await handle.result() == "COMPLETED"
                assert (await handle.describe()).run_id == run_id
            assert effects(db, goal) == before
            history = await handle.fetch_history()
            assert scheduled(history) == ["r1:inspect", "r1:verify"]
            started = [
                event.activity_task_started_event_attributes
                for event in history.events
                if event.HasField("activity_task_started_event_attributes")
            ]
            retries = [
                history.events[s.scheduled_event_id - 1].activity_task_scheduled_event_attributes
                for s in started
                if s.attempt == 2
            ]
            assert [a.activity_id for a in retries] == ["r1:verify"]
            assert all(s.attempt <= 2 for s in started)
            replay = await Replayer(workflows=[GoalWorkflow]).replay_workflow(history)
            assert replay.replay_failure is None
            with connect(db.admin) as conn:
                rows = conn.execute(
                    """SELECT task_id,started_at,ended_at,status FROM tasks.task_attempts
                       WHERE goal_id=%s ORDER BY started_at""",
                    (goal,),
                ).fetchall()
            assert [(row[0], row[3]) for row in rows] == [
                ("inspect", "COMPLETED"),
                ("verify", "COMPLETED"),
            ]
            assert rows[0][2] <= rows[1][1]
            record_property("workflow_id", handle.id)
            record_property("same_run_before_after", run_id)
            record_property("before_kill_after_restart", "RUNNING verify ACK pending -> COMPLETED")
            record_property("verify_temporal_attempts", 2)
            record_property("unchanged_distinct_verified_effects", len(before))
            record_property("history_events_replayed", len(history.events))

    asyncio.run(scenario())


def cancel_waiting_goal(db, goal):
    # Keep the Temporal worker event loop running while the API obtains DB locks.
    opts = {"params": {"project_id": str(db.project_a)}, "headers": workflow_auth(db)}
    base = f"/api/v1/goals/{goal}"
    with TestClient(create_app(db.settings, db.gateway)) as api:
        snap = api.get(base + "/workflow", **opts).json()
        assert snap["status"] == "WAITING_OWNER"
        response = api.post(base + "/cancel", **opts, json={"expected_version": snap["version"]})
        assert response.status_code == 202


@pytest.mark.gate("P04-T04")
@pytest.mark.parametrize("cancel", [False, True], ids=["expire", "cancel"])
def test_early_duplicate_signal_cannot_answer_or_cancel(
    workflow_database, workflow_goal, temporal_address, cancel, record_property
):
    db, goal = workflow_database, workflow_goal

    async def scenario():
        async with execution(db, temporal_address, goal) as (relay, engine, (handle,)):
            early = str(uuid4())
            await handle.signal(COMMAND_SIGNAL, early)
            await handle.signal(COMMAND_SIGNAL, early)
            fixture = FixtureBehavior(ask_owner=True, question_ttl_seconds=3600 if cancel else 3)
            async with build_worker(
                relay.client, GoalActivities(engine, fixture=fixture), task_queue=relay.task_queue
            ):
                while (snapshot := await handle.query("snapshot"))["phase"] != "WAITING_OWNER":
                    await asyncio.sleep(0.05)
                assert snapshot["signal_count"] == 1 and snapshot["question_id"]
                assert not effects(db, goal)
                if cancel:
                    # Fast-forward a full hour of workflow time. The database
                    # clock has NOT advanced, so this cannot manufacture expiry.
                    assert await TimeSkipper(relay.client).fast_forward(handle, timedelta(hours=1))
                    assert (await handle.query("snapshot"))["phase"] == "WAITING_OWNER"
                    await asyncio.to_thread(cancel_waiting_goal, db, goal)
                    assert await relay.deliver_one() == "DELIVERED"
                assert await handle.result() == ("CANCELLED" if cancel else "FAILED")
                history = await handle.fetch_history()
                assert not scheduled(history)
                assert any(e.HasField("timer_fired_event_attributes") for e in history.events)
                assert (
                    await Replayer(workflows=[GoalWorkflow]).replay_workflow(history)
                ).replay_failure is None
            with connect(db.admin) as conn:
                states = conn.execute(
                    "SELECT state FROM owner_decisions.questions WHERE goal_id=%s", (goal,)
                ).fetchall()
            assert states == [("CANCELLED" if cancel else "EXPIRED",)]
            record_property("early_commands_after_dedup", snapshot["signal_count"])
            record_property("terminal_question", states[0][0])
            record_property("tasks_dispatched", 0)

    asyncio.run(scenario())


@pytest.mark.gate("P04-T11")
def test_two_goals_have_independent_four_slot_limits(
    workflow_database, workflow_goal, temporal_address, record_property
):
    db = workflow_database
    goals = [workflow_goal, create_workflow_goal(db, owner="b")]

    async def scenario():
        async with execution(db, temporal_address, *goals) as (relay, engine, handles):
            fixture = FixtureBehavior(wide_plan=True, pause_task="*", pause_seconds=0.8)
            async with build_worker(
                relay.client, GoalActivities(engine, fixture=fixture), task_queue=relay.task_queue
            ):
                assert await asyncio.gather(*(h.result() for h in handles)) == ["COMPLETED"] * 2
                assert len({h.id for h in handles}) == 2
                for handle in handles:
                    assert (await handle.query("snapshot"))["peak_parallel"] == 4
                    assert scheduled(await handle.fetch_history()) == [
                        "r1:inspect",
                        *[f"r1:inspect_{i}" for i in range(1, 6)],
                        "r1:verify",
                    ]
            assert len({row[1] for goal in goals for row in effects(db, goal)}) == 14
            with connect(db.admin) as conn:
                rows = conn.execute(
                    """SELECT goal_id,started_at,ended_at FROM tasks.task_attempts
                       WHERE goal_id IN (%s,%s)""",
                    tuple(goals),
                ).fetchall()
            assert len(rows) == 14
            for goal in goals:
                intervals = [(s, e) for g, s, e in rows if g == goal]
                peak = max(sum(s <= t < e for s, e in intervals) for t, _ in intervals)
                assert 1 < peak <= 4
                record_property(f"peak_db_attempts_{goal}", peak)
            assert max(min(s for g, s, e in rows if g == goal) for goal in goals) < min(
                max(e for g, s, e in rows if g == goal) for goal in goals
            )

    asyncio.run(scenario())


@pytest.mark.gate("P04-T03")
@pytest.mark.gate("P04-T05")
@pytest.mark.gate("P04-T12")
@pytest.mark.parametrize(
    ("fixture", "terminal", "expected"),
    [
        (
            FixtureBehavior(transient_task="inspect", fail_task="verify"),
            "PARTIAL",
            [("inspect", "RETRY_WAIT"), ("inspect", "COMPLETED"), ("verify", "FAILED")],
        ),
        (FixtureBehavior(fail_task="inspect"), "FAILED", [("inspect", "FAILED")]),
        (
            FixtureBehavior(optional_task=True, fail_task="optional"),
            "COMPLETED",
            [("inspect", "COMPLETED"), ("optional", "FAILED"), ("verify", "COMPLETED")],
        ),
    ],
    ids=["transient_then_invalid", "block_dependent", "optional_failure"],
)
def test_temporal_retry_classification_and_partial_results(
    workflow_database, workflow_goal, temporal_address, fixture, terminal, expected, record_property
):
    db, goal = workflow_database, workflow_goal

    async def scenario():
        async with execution(db, temporal_address, goal) as (relay, engine, (handle,)):
            async with build_worker(
                relay.client, GoalActivities(engine, fixture=fixture), task_queue=relay.task_queue
            ):
                assert await handle.result() == terminal
                history = await handle.fetch_history()
                failed = [
                    e.activity_task_failed_event_attributes
                    for e in history.events
                    if e.HasField("activity_task_failed_event_attributes")
                ]
                assert len(failed) == 1
                invalid = failed[0].failure.application_failure_info
                assert invalid.type == "INVALID" and invalid.non_retryable
                assert scheduled(history) == [
                    f"r1:{key}" for key in sorted({k for k, _ in expected})
                ]
                # Task deliveries may outlast an outage; the SQL fence still allows three attempts.
                assert {
                    (a.activity_type.name == "run_task", a.retry_policy.maximum_attempts)
                    for e in history.events
                    if e.HasField("activity_task_scheduled_event_attributes")
                    for a in (e.activity_task_scheduled_event_attributes,)
                } == {(True, 70), (False, 3)}
        with connect(db.admin) as conn:
            actual = conn.execute(
                """SELECT task_id,status FROM tasks.task_attempts WHERE goal_id=%s
                   ORDER BY task_id,attempt_no""",
                (goal,),
            ).fetchall()
        assert actual == expected
        record_property("durable_attempts", str(actual))
        record_property("terminal", terminal)

    asyncio.run(scenario())


@pytest.mark.gate("P04-T09")
def test_supervisor_reloads_new_revision_before_next_ready_batch(
    workflow_database, workflow_goal, temporal_address, record_property
):
    db, goal = workflow_database, workflow_goal

    async def scenario():
        async with execution(db, temporal_address, goal) as (relay, engine, (handle,)):
            fixture = FixtureBehavior(replan_after="inspect")
            async with build_worker(
                relay.client, GoalActivities(engine, fixture=fixture), task_queue=relay.task_queue
            ):
                assert await handle.result() == "COMPLETED"
                assert (await handle.query("snapshot"))["revision"] == 2
                ids = scheduled(await handle.fetch_history())
                assert ids == ["r1:inspect", "r2:verify"]
        with connect(db.admin) as conn:
            rows = conn.execute(
                """SELECT revision,task_id,reused_from,id FROM tasks.task_results
                   WHERE goal_id=%s AND verified ORDER BY revision,task_id""",
                (goal,),
            ).fetchall()
        assert len(rows) == 3
        assert rows[1][:3] == (2, "inspect", rows[0][3])
        assert rows[2][:3] == (2, "verify", None)
        record_property("activities_after_replan", str(ids))

    asyncio.run(scenario())


@pytest.mark.gate("P04-T06")
@pytest.mark.security
@pytest.mark.parametrize("wrong_memo", [False, True], ids=["missing-memo", "wrong-memo"])
def test_foreign_start_rejected_before_any_activity(
    workflow_database, workflow_goal, temporal_address, wrong_memo, record_property
):
    db, goal = workflow_database, workflow_goal

    async def scenario():
        client = await Client.connect(temporal_address)
        queue = f"buddy-foreign-test-{uuid4()}"
        bridge = create_async_engine(db.relay.url(), hide_parameters=True)
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            async with asyncio.timeout(35):
                handle = await client.start_workflow(
                    GoalWorkflow.run,
                    str(goal),
                    id=workflow_id(goal),
                    task_queue=queue,
                    memo={"start_command": str(uuid4())} if wrong_memo else {},
                )
                async with build_worker(client, GoalActivities(engine), task_queue=queue):
                    with pytest.raises(WorkflowFailureError) as failure:
                        await handle.result()
                    assert isinstance(failure.value.cause, ApplicationError)
                    assert failure.value.cause.message == "UNBOUND_WORKFLOW_START"
                    assert await Relay(bridge, client, queue).deliver_one() == "CONFLICT"
                history = await handle.fetch_history()
                assert not any(
                    e.HasField("activity_task_scheduled_event_attributes") for e in history.events
                )
                with connect(db.admin) as conn:
                    assert conn.execute(
                        "SELECT status FROM goals.goals WHERE id=%s", (goal,)
                    ).fetchone() == ("COMMITTED",)
                    for table in (
                        "plans.plan_revisions",
                        "tasks.task_attempts",
                        "tasks.task_results",
                    ):
                        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
                record_property("foreign_start", "wrong memo" if wrong_memo else "missing memo")
                record_property("foreign_scheduled_activities", 0)
        finally:
            await engine.dispose()
            await bridge.dispose()

    asyncio.run(scenario())


class FinalizationFault(GoalActivities):
    """Transient storage failure at finalization only, isolated to this test worker."""

    def __init__(self, engine, *, permanently: bool):
        super().__init__(engine)
        self.calls = 0
        self.permanently = permanently

    @activity.defn(name="finish_goal")
    async def finish_goal(self, request: FinishRequest) -> str:
        self.calls += 1
        if self.permanently or self.calls <= 3:  # exhaust the first SDK retry policy
            raise ApplicationError("FIXTURE_STORAGE_UNAVAILABLE", type="TRANSIENT")
        return await super().finish_goal(request)


@pytest.mark.gate("P04-T12")
@pytest.mark.chaos
@pytest.mark.parametrize("permanent", [False, True], ids=["recover", "exhaust"])
def test_finalization_outage_never_reruns_or_claims_unconfirmed_work(
    workflow_database, workflow_goal, temporal_address, permanent, record_property
):
    db, goal = workflow_database, workflow_goal

    async def scenario():
        async with execution(db, temporal_address, goal) as (relay, engine, (handle,)):
            activities = FinalizationFault(engine, permanently=permanent)
            async with build_worker(relay.client, activities, task_queue=relay.task_queue):
                await TimeSkipper(relay.client).fast_forward(handle)
                assert await handle.result() == ("REQUIRES_REVIEW" if permanent else "COMPLETED")
                description = await handle.describe()
                assert await description.memo_value(FINALIZATION_MEMO, None) == (
                    FINALIZATION_UNCONFIRMED if permanent else None
                )
                history = await handle.fetch_history()
                assert scheduled(history) == ["r1:inspect", "r1:verify"]
                timers_fired = sum(
                    e.HasField("timer_fired_event_attributes") for e in history.events
                )
                assert timers_fired == (7 if permanent else 1)
                assert (
                    await Replayer(workflows=[GoalWorkflow]).replay_workflow(history)
                ).replay_failure is None
            assert len(effects(db, goal)) == 2
            with connect(db.admin) as conn:
                stored = conn.execute(
                    "SELECT status FROM goals.goals WHERE id=%s", (goal,)
                ).fetchone()
            assert stored == (("RUNNING",) if permanent else ("COMPLETED",))
            await FinalizationReconciler(relay.engine, relay.client, relay.task_queue).poll()
            with connect(db.admin) as conn:
                repaired = conn.execute(
                    "SELECT status FROM goals.goals WHERE id=%s", (goal,)
                ).fetchone()
            assert repaired == (("REQUIRES_REVIEW",) if permanent else ("COMPLETED",))
            assert len(effects(db, goal)) == 2
            record_property("database_outcome_after_reconciliation", repaired[0])
            assert activities.calls == (24 if permanent else 4)
            record_property("finalization_activity_attempts", activities.calls)
            record_property("durable_finalization_backoff_timers", timers_fired)
            record_property("unchanged_verified_effects", 2)

    asyncio.run(scenario())


class WaitingGoalActivities(GoalActivities):
    def __init__(self, engine, waiting_goal):
        super().__init__(
            engine, fixture=FixtureBehavior(wide_plan=True, pause_task="*", pause_seconds=0.8)
        )
        self.waiting_goal = str(waiting_goal)
        self.waiting = GoalActivities(
            engine, fixture=FixtureBehavior(ask_owner=True, question_ttl_seconds=3)
        )

    @activity.defn(name="load_plan")
    async def load_plan(self, goal_id: str) -> PlanSnapshot:
        activities = self.waiting if goal_id == self.waiting_goal else super()
        return await activities.load_plan(goal_id)


@pytest.mark.gate("P04-T11")
def test_one_waiting_goal_expires_without_stalling_another(
    workflow_database, workflow_goal, temporal_address, record_property
):
    db, waiter = workflow_database, workflow_goal
    runnable = create_workflow_goal(db, owner="b")

    async def scenario():
        async with execution(db, temporal_address, waiter, runnable) as (relay, engine, handles):
            async with build_worker(
                relay.client, WaitingGoalActivities(engine, waiter), task_queue=relay.task_queue
            ):
                assert await asyncio.gather(*(h.result() for h in handles)) == [
                    "FAILED",
                    "COMPLETED",
                ]
            waiting_history, running_history = [await h.fetch_history() for h in handles]
            assert not scheduled(waiting_history)
            assert len(scheduled(running_history)) == 7
            wait_started = next(
                e.event_time.ToNanoseconds()
                for e in waiting_history.events
                if e.HasField("timer_started_event_attributes")
            )
            wait_expired = next(
                e.event_time.ToNanoseconds()
                for e in waiting_history.events
                if e.HasField("timer_fired_event_attributes")
            )
            task_dispatch_times = [
                e.event_time.ToNanoseconds()
                for e in running_history.events
                if e.activity_task_scheduled_event_attributes.activity_type.name == "run_task"
            ]
            assert any(wait_started < t < wait_expired for t in task_dispatch_times)
            assert len(effects(db, runnable)) == 7 and not effects(db, waiter)
            with connect(db.admin) as conn:
                assert conn.execute(
                    "SELECT state FROM owner_decisions.questions WHERE goal_id=%s", (waiter,)
                ).fetchone() == ("EXPIRED",)
            record_property("waiting_goal_outcome", "EXPIRED / FAILED, no tasks dispatched")
            record_property("other_goal_outcome", "COMPLETED, 7 independent verified tasks")

    asyncio.run(scenario())
