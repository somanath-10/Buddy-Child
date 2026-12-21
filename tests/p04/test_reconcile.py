"""Private relay reconciliation with real pinned Temporal histories and scoped PostgreSQL."""

import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from _reconcile_run import FixtureRun
from alembic import command as migrations
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from psycopg.errors import InsufficientPrivilege
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.service import RPCError, RPCStatusCode
from temporalio.worker import Worker

from buddy.workflows import reconcile
from buddy.workflows.activities import GoalActivities
from buddy.workflows.contracts import (
    START_COMMAND_MEMO,
    WORKFLOW_NAME,
    FinishRequest,
    TaskRequest,
    start_command_id,
)
from buddy.workflows.reconcile import FinalizationReconciler
from buddy.workflows.relay import Relay, workflow_id

pytestmark = [pytest.mark.integration, pytest.mark.chaos, pytest.mark.gate("P04-T06")]


def snapshot(db, goal):
    with connect(db.admin) as conn:
        return conn.execute(
            """
            SELECT g.status,g.version,
                (SELECT count(*) FROM tasks.task_attempts a WHERE a.goal_id=g.id),
                (SELECT count(*) FROM tasks.task_results r WHERE r.goal_id=g.id)
            FROM goals.goals g WHERE g.id=%s
            """,
            (goal,),
        ).fetchone()


@pytest.mark.gate("P04-T12")
def test_rotating_reconciliation_preserves_evidence_and_only_marks_exact_unconfirmed_runs(
    workflow_database, temporal_address, monkeypatch, record_property
):
    db = workflow_database
    goals = sorted(create_workflow_goal(db) for _ in range(5))
    running, missing, wrong, foreign, target = goals
    monkeypatch.setattr(reconcile, "_PAGE_SIZE", 2)
    monkeypatch.setattr(reconcile, "_POLL_SECONDS", 0)

    async def scenario():
        client = await Client.connect(temporal_address)
        queue = f"reconcile-{uuid4()}"
        bridge = create_async_engine(db.relay.url(), hide_parameters=True)
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            async with (
                asyncio.timeout(30),
                Worker(client, task_queue=queue, workflows=[FixtureRun]),
            ):
                relay = Relay(bridge, client, queue)
                for _ in goals:
                    assert await relay.deliver_one() == "DELIVERED"
                activities = GoalActivities(engine)
                await activities.load_plan(str(target))
                assert (await activities.run_task(TaskRequest(str(target), 1, "inspect"))).verified
                for goal, mode in (
                    (missing, "missing"),
                    (wrong, "wrong-result"),
                    (foreign, "foreign"),
                    (target, "unconfirmed"),
                ):
                    handle = client.get_workflow_handle(workflow_id(goal))
                    await handle.signal("close", mode)
                    assert await handle.result() == (
                        "COMPLETED" if mode == "wrong-result" else "REQUIRES_REVIEW"
                    )
                before = snapshot(db, target)
                assert before[0] == "RUNNING" and before[2:] == (1, 1)
                wrong_queue = FinalizationReconciler(bridge, client, "foreign-queue")
                for _ in range(3):
                    await wrong_queue.poll()
                assert snapshot(db, target) == before
                # Both relay replicas see the same unresolved run; CAS must win only once.
                replicas = [FinalizationReconciler(bridge, client, queue) for _ in range(2)]
                for _ in range(2):
                    await asyncio.gather(*(replica.poll() for replica in replicas))
                assert snapshot(db, target) == before
                await asyncio.gather(*(replica.poll() for replica in replicas))
                after = snapshot(db, target)
                assert after == ("REQUIRES_REVIEW", before[1] + 1, 1, 1)
                with connect(db.admin) as conn:
                    assert conn.execute(
                        "SELECT target_id, result FROM audit.audit_events "
                        "WHERE event='goal_finalization_unconfirmed'"
                    ).fetchall() == [(target, "quarantined")]
                with pytest.raises(ApplicationError):
                    await activities.run_task(TaskRequest(str(target), 1, "verify"))
                assert (
                    await activities.finish_goal(FinishRequest(str(target), 1, "VERIFY"))
                    == "REQUIRES_REVIEW"
                )
                assert snapshot(db, target) == after
                for goal in (running, missing, wrong, foreign):
                    assert snapshot(db, goal) == ("COMMITTED", 1, 0, 0)
                # Once the cursor wraps, a formerly running goal is considered again.
                handle = client.get_workflow_handle(workflow_id(running))
                await handle.signal("close", "failed")
                with pytest.raises(WorkflowFailureError):
                    await handle.result()
                await replicas[0].poll()
                assert snapshot(db, running)[0] == "REQUIRES_REVIEW"
                assert snapshot(db, target) == after
                assert await relay.deliver_one() is None
                record_property("reconciliation_page_size", 2)
                record_property("preserved_verified_results", 1)
        finally:
            await engine.dispose()
            await bridge.dispose()

    asyncio.run(scenario())


@pytest.mark.security
def test_timed_out_exact_start_is_quarantined_once(
    workflow_database, workflow_goal, temporal_address, monkeypatch, caplog
):
    db, goal = workflow_database, workflow_goal

    async def scenario():
        client = await Client.connect(temporal_address)
        queue = f"reconcile-timeout-{uuid4()}"
        bridge = create_async_engine(db.relay.url(), hide_parameters=True)
        try:
            async with asyncio.timeout(20):
                command = start_command_id(str(goal))
                handle = await client.start_workflow(
                    WORKFLOW_NAME,
                    str(goal),
                    id=workflow_id(goal),
                    task_queue=queue,
                    run_timeout=timedelta(seconds=1),
                    memo={START_COMMAND_MEMO: command},
                )
                relay = Relay(bridge, client, queue)
                assert await relay.deliver_one() == "DELIVERED"
                with pytest.raises(WorkflowFailureError):
                    await handle.result(follow_runs=False)
                assert (await handle.describe()).status.name == "TIMED_OUT"
                for identity in (db.gateway, db.worker):
                    with connect(identity, autocommit=True) as conn:
                        with pytest.raises(InsufficientPrivilege):
                            conn.execute("SELECT * FROM workflow_bridge.review_candidates(NULL, 1)")
                        with pytest.raises(InsufficientPrivilege):
                            conn.execute(
                                "SELECT workflow_bridge.require_review(%s,%s,%s,'TIMED_OUT')",
                                (goal, handle.result_run_id, UUID(command)),
                            )
                with connect(db.relay) as conn:
                    assert not conn.execute(
                        "SELECT workflow_bridge.require_review(%s,%s,%s,'COMPLETED')",
                        (goal, handle.result_run_id, UUID(command)),
                    ).fetchone()[0]
                    for run, stamp in (
                        (str(uuid4()), UUID(command)),
                        (handle.result_run_id, uuid4()),
                    ):
                        assert not conn.execute(
                            "SELECT workflow_bridge.require_review(%s,%s,%s,'TIMED_OUT')",
                            (goal, run, stamp),
                        ).fetchone()[0]
                # A service outage defers the exact run; repeated hot-loop polls are throttled.
                calls = []

                async def unavailable(pinned, **kwargs):
                    calls.append((pinned.id, pinned.run_id))
                    raise RPCError("private-fixture-canary", RPCStatusCode.UNAVAILABLE, b"")

                with monkeypatch.context() as patch:
                    patch.setattr(type(handle), "describe", unavailable)
                    checker = FinalizationReconciler(bridge, client, queue)
                    await checker.poll()
                    await checker.poll()
                assert calls == [(handle.id, handle.result_run_id)]
                assert "private-fixture-canary" not in caplog.text
                assert snapshot(db, goal) == ("COMMITTED", 1, 0, 0)
                await FinalizationReconciler(bridge, client, queue).poll()
                after = snapshot(db, goal)
                assert after[0] == "REQUIRES_REVIEW" and after[2:] == (0, 0)
                await FinalizationReconciler(bridge, client, queue).poll()
                assert snapshot(db, goal) == after
        finally:
            await bridge.dispose()

    asyncio.run(scenario())


@pytest.mark.gate("P04-T12")
@pytest.mark.security
@pytest.mark.parametrize("reason", ["CANCELED", "TERMINATED"])
def test_external_closure_quarantines_only_the_exact_start_without_retry(
    workflow_database, workflow_goal, temporal_address, reason
):
    db, goal = workflow_database, workflow_goal
    config = Config(str(ROOT / "alembic.ini"))
    migrations.upgrade(config, "0022_external_workflow_closure")

    async def scenario():
        client = await Client.connect(temporal_address)
        queue = f"reconcile-external-{uuid4()}"
        bridge = create_async_engine(db.relay.url(), hide_parameters=True)
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            async with (
                asyncio.timeout(30),
                Worker(client, task_queue=queue, workflows=[FixtureRun]),
            ):
                relay = Relay(bridge, client, queue)
                assert await relay.deliver_one() == "DELIVERED"
                activities = GoalActivities(engine)
                await activities.load_plan(str(goal))
                assert (await activities.run_task(TaskRequest(str(goal), 1, "inspect"))).verified
                before = snapshot(db, goal)
                assert before[0] == "RUNNING" and before[2:] == (1, 1)

                run_id = (await client.get_workflow_handle(workflow_id(goal)).describe()).run_id
                handle = client.get_workflow_handle(workflow_id(goal), run_id=run_id)
                if reason == "CANCELED":
                    await handle.cancel()
                else:
                    await handle.terminate(reason="external fixture closure")
                with pytest.raises(WorkflowFailureError):
                    await handle.result(follow_runs=False)
                assert (await handle.describe()).status.name == reason

                await FinalizationReconciler(bridge, client, "different-queue").poll()
                assert snapshot(db, goal) == before
                for identity in (db.gateway, db.worker):
                    with connect(identity, autocommit=True) as conn:
                        with pytest.raises(InsufficientPrivilege):
                            conn.execute(
                                "SELECT workflow_bridge.require_review(%s,%s,%s,%s)",
                                (goal, run_id, UUID(start_command_id(str(goal))), reason),
                            )

                # Concurrent relays and subsequent polls must preserve one audit receipt
                # and never create a task or redrive a Temporal command.
                await asyncio.gather(
                    FinalizationReconciler(bridge, client, queue).poll(),
                    FinalizationReconciler(bridge, client, queue).poll(),
                )
                after = ("REQUIRES_REVIEW", before[1] + 1, 1, 1)
                assert snapshot(db, goal) == after
                await FinalizationReconciler(bridge, client, queue).poll()
                assert snapshot(db, goal) == after
                assert await relay.deliver_one() is None
                assert (await handle.describe()).status.name == reason
                with connect(db.admin) as conn:
                    assert conn.execute(
                        "SELECT target_id, result FROM audit.audit_events "
                        "WHERE event='goal_finalization_unconfirmed'"
                    ).fetchall() == [(goal, "quarantined")]
        finally:
            await engine.dispose()
            await bridge.dispose()

    asyncio.run(scenario())
