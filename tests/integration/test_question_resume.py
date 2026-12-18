"""A stopped Temporal worker does not prevent a scoped owner from answering."""

import asyncio
from uuid import UUID, uuid4

import pytest
from conftest import connect, workflow_auth
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

from buddy.gateway.app import create_app
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import COMMAND_SIGNAL
from buddy.workflows.relay import Relay, workflow_id
from buddy.workflows.worker import build_worker


@pytest.mark.integration
@pytest.mark.chaos
@pytest.mark.gate("P04-T07")
def test_answer_while_worker_stopped_resumes_same_run_once(
    temporal_address, workflow_database, workflow_goal, record_property
):
    db, goal = workflow_database, workflow_goal
    queue = f"buddy-question-{uuid4().hex}"

    def query(statement, *args):
        with connect(db.admin) as conn:
            return conn.execute(statement, args).fetchall()

    def owner_answer(question_id):
        with TestClient(create_app(db.settings, db.gateway)) as api:
            path = f"/api/v1/questions/{question_id}"
            params = {"project_id": str(db.project_a)}
            headers = workflow_auth(db)
            response = api.get(path, params=params, headers=headers)
            assert response.status_code == 200
            q = response.json()
            assert q["state"] == "OPEN" and q["goal_id"] == str(goal)
            headers["Idempotency-Key"] = str(uuid4())
            fact = {
                "expected_version": q["version"],
                "decision_digest": q["decision_digest"],
                "response_kind": "choice",
                "choice_id": "continue",
            }
            responses = [
                api.post(f"{path}/answer", params=params, headers=headers, json=fact)
                for _ in range(2)
            ]
            assert [r.status_code for r in responses] == [202, 202]
            assert responses[0].json() == responses[1].json()
            assert responses[0].json()["state"] == "ANSWERED"
            return UUID(responses[0].json()["answer_id"])

    async def scenario():
        client = await Client.connect(temporal_address)
        relay_engine = create_async_engine(db.relay.url(), hide_parameters=True)
        worker_engine = create_async_engine(db.worker.url(), hide_parameters=True)
        relay = Relay(relay_engine, client, task_queue=queue)
        try:
            assert await relay.deliver_one() == "DELIVERED"
            [(run_id,)] = query(
                "SELECT run_id FROM workflow_bridge.deliveries WHERE goal_id=%s", goal
            )
            assert run_id
            handle = client.get_workflow_handle(workflow_id(goal), run_id=run_id)
            activities = GoalActivities(worker_engine, fixture=FixtureBehavior(ask_owner=True))
            async with build_worker(client, activities, task_queue=queue):
                async with asyncio.timeout(30):
                    while True:
                        snapshot = await handle.query("snapshot")
                        if snapshot["phase"] == "WAITING_OWNER":
                            break
                        assert snapshot["phase"] == "PLANNING", snapshot
                        await asyncio.sleep(0.05)
            # No worker and no worker DB connection while both POSTs and the
            # actual signal delivery take place. Temporal retains that wakeup.
            await worker_engine.dispose()
            assert snapshot["signal_count"] == 0
            question_id = UUID(snapshot["question_id"])
            [(waiting_status, version)] = query("SELECT status,version FROM goals.goals")
            assert waiting_status == "WAITING_OWNER"
            answer_id = await asyncio.to_thread(owner_answer, question_id)
            assert await relay.deliver_one() == "DELIVERED"
            assert await relay.deliver_one() is None
            assert query("SELECT status,version FROM goals.goals") == [(waiting_status, version)]
            assert not query("SELECT id FROM tasks.task_attempts")
            assert query("SELECT id,state,version FROM owner_decisions.questions") == [
                (question_id, "ANSWERED", 2)
            ]
            assert query("SELECT question_id,priority FROM notifier.outbox") == [
                (question_id, "P0")
            ]
            assert query("SELECT id,question_id FROM owner_decisions.answers") == [
                (answer_id, question_id)
            ]
            [(command_id, subject_ref, signal_run)] = query("""
                SELECT c.id,c.subject_ref,d.run_id FROM workflow_bridge.command_outbox c
                JOIN workflow_bridge.deliveries d ON c.id=d.command_id
                WHERE c.kind='workflow.signal' AND d.signal_kind='answer' AND d.delivered_at IS NOT NULL
            """)
            assert subject_ref == answer_id and signal_run == run_id
            # A new worker with no fixture state must recover from history and
            # the persisted answer, not from any reference to the original worker.
            async with build_worker(client, GoalActivities(worker_engine), task_queue=queue):
                async with asyncio.timeout(35):
                    assert await handle.result(follow_runs=False) == "COMPLETED"
            assert (await handle.describe()).run_id == run_id
            history = await handle.fetch_history()
            signals = [
                event.workflow_execution_signaled_event_attributes
                for event in history.events
                if event.HasField("workflow_execution_signaled_event_attributes")
            ]
            assert len(signals) == 1 and signals[0].signal_name == COMMAND_SIGNAL
            assert await client.data_converter.decode(signals[0].input.payloads) == [
                str(command_id)
            ]
            activities_scheduled = [
                event.activity_task_scheduled_event_attributes.activity_type.name
                for event in history.events
                if event.HasField("activity_task_scheduled_event_attributes")
            ]
            assert (
                activities_scheduled.count("load_plan")
                == activities_scheduled.count("finish_goal")
                == 1
            )
            task_count = query("SELECT count(*) FROM tasks.tasks")[0][0]
            assert task_count > 0 and activities_scheduled.count("run_task") == task_count
            assert query("SELECT count(*),count(DISTINCT task_id) FROM tasks.task_attempts") == [
                (task_count, task_count)
            ]
            assert query("SELECT count(*) FROM tasks.task_results WHERE verified") == [
                (task_count,)
            ]
            # Exactly one WAITING_OWNER -> RUNNING -> VERIFYING -> COMPLETED.
            assert query("SELECT status,version FROM goals.goals") == [("COMPLETED", version + 3)]
            assert not query(
                "SELECT tablename FROM pg_tables WHERE tablename IN ('approvals','action_proposals','action_ledger','tool_calls')"
            )
            record_property("persisted_answer_commands", len(signals))
            record_property("verified_fixture_tasks", task_count)
        finally:
            await worker_engine.dispose()
            await relay_engine.dispose()

    asyncio.run(scenario())
