"""Only the exact relay-confirmed Temporal run can perform business work."""

import asyncio
from uuid import uuid4

import pytest
from conftest import connect
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client, WorkflowFailureError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError

from buddy.workflows import relay
from buddy.workflows.activities import GoalActivities
from buddy.workflows.contracts import START_COMMAND_MEMO, WORKFLOW_NAME, start_command_id
from buddy.workflows.worker import build_worker

pytestmark = [pytest.mark.integration, pytest.mark.chaos, pytest.mark.gate("P04-T06")]


def snapshot(db, goal):
    with connect(db.admin) as conn:
        return conn.execute(
            """
            SELECT g.status,g.version,
                (SELECT count(*) FROM plans.plan_revisions p WHERE p.goal_id=g.id),
                (SELECT count(*) FROM tasks.task_attempts a WHERE a.goal_id=g.id),
                (SELECT count(*) FROM tasks.task_results r WHERE r.goal_id=g.id)
            FROM goals.goals g WHERE g.id=%s
            """,
            (goal,),
        ).fetchone()


def test_worker_waits_for_lost_relay_ack_then_uses_same_run(
    workflow_database, workflow_goal, temporal_address, monkeypatch, record_property
):
    db, goal = workflow_database, workflow_goal

    async def scenario():
        client = await Client.connect(temporal_address, identity="p04-ack-admission")
        bridge = create_async_engine(db.relay.url(), hide_parameters=True)
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        queue = f"admission-{uuid4()}"
        captured = []

        async def lose_ack(_engine, claim, *, run_id, error):
            assert run_id and not error
            captured.append((claim.command_id, run_id))
            raise ConnectionError("local relay lost ACK")

        try:
            async with (
                asyncio.timeout(35),
                build_worker(client, GoalActivities(engine), task_queue=queue),
            ):
                with monkeypatch.context() as patch:
                    patch.setattr(relay, "finish_claim", lose_ack)
                    with pytest.raises(ConnectionError, match="local relay lost ACK"):
                        await relay.Relay(bridge, client, queue).deliver_one()
                [(command, run_id)] = captured
                handle = client.get_workflow_handle(f"goal:{goal}", run_id=run_id)
                # Observe SDK rejection while a real worker polls, not mere absence
                # of progress because the worker was down during the lost ACK.
                while True:
                    pending = (await handle.describe()).raw_description.pending_activities
                    if any(
                        p.activity_type.name == "load_plan"
                        and p.last_failure.application_failure_info.type == "START_NOT_CONFIRMED"
                        for p in pending
                    ):
                        break
                    await asyncio.sleep(0.05)
                assert snapshot(db, goal) == ("COMMITTED", 1, 0, 0, 0)
                # Accelerate only this test's abandoned relay lease.
                with connect(db.admin) as conn:
                    conn.execute(
                        "UPDATE workflow_bridge.deliveries SET retry_at=now() WHERE command_id=%s",
                        (command,),
                    )
                assert await relay.Relay(bridge, client, queue).deliver_one() == "DELIVERED"
                assert await handle.result(follow_runs=False) == "COMPLETED"
                assert (await handle.describe()).run_id == run_id
                assert snapshot(db, goal)[2:] == (1, 2, 2)
                record_property("admitted_run_id", run_id)
        finally:
            await engine.dispose()
            await bridge.dispose()

    asyncio.run(scenario())


def test_replacement_with_matching_memo_and_workflow_id_cannot_run(
    workflow_database, workflow_goal, temporal_address, record_property
):
    db, goal = workflow_database, workflow_goal

    async def scenario():
        client = await Client.connect(temporal_address, identity="p04-wrong-run-admission")
        bridge = create_async_engine(db.relay.url(), hide_parameters=True)
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        queue = f"admission-{uuid4()}"
        try:
            async with asyncio.timeout(30):
                assert await relay.Relay(bridge, client, queue).deliver_one() == "DELIVERED"
                original = client.get_workflow_handle(f"goal:{goal}")
                admitted = (await original.describe()).run_id
                # Simulate an operator introducing a second incarnation despite the
                # relay's reject-duplicate policy. Both runs are disposable fixtures.
                await original.terminate(reason="P04 synthetic replacement")
                replacement = await client.start_workflow(
                    WORKFLOW_NAME,
                    str(goal),
                    id=f"goal:{goal}",
                    task_queue=queue,
                    id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
                    memo={START_COMMAND_MEMO: start_command_id(str(goal))},
                )
                assert replacement.result_run_id and replacement.result_run_id != admitted
                async with build_worker(client, GoalActivities(engine), task_queue=queue):
                    with pytest.raises(WorkflowFailureError) as rejected:
                        await replacement.result(follow_runs=False)
                    assert isinstance(rejected.value.cause, ApplicationError)
                    assert rejected.value.cause.type == "DENIED"
                history = await replacement.fetch_history()
                scheduled = [
                    e.activity_task_scheduled_event_attributes.activity_type.name
                    for e in history.events
                    if e.HasField("activity_task_scheduled_event_attributes")
                ]
                failures = [
                    e.activity_task_failed_event_attributes.failure.application_failure_info
                    for e in history.events
                    if e.HasField("activity_task_failed_event_attributes")
                ]
                assert scheduled == ["load_plan"]
                assert failures and failures[0].type == "START_CONFLICT"
                assert failures[0].non_retryable
                assert snapshot(db, goal) == ("COMMITTED", 1, 0, 0, 0)
                record_property("admitted_run_id", admitted)
                record_property("rejected_run_id", replacement.result_run_id)
        finally:
            await engine.dispose()
            await bridge.dispose()

    asyncio.run(scenario())
