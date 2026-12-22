"""Real disposable PostgreSQL and Temporal. No worker consumes these isolated queues."""

import asyncio
from uuid import UUID, uuid4

import pytest
from conftest import connect, workflow_auth
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

from buddy.gateway.app import create_app
from buddy.module_events import postgres
from buddy.module_events.progress import BoundedProgressBus
from buddy.workflows import relay
from buddy.workflows.contracts import COMMAND_SIGNAL, WORKFLOW_NAME

pytestmark = [pytest.mark.integration, pytest.mark.chaos]


def delivery(db, kind):
    with connect(db.admin) as conn:
        rows = conn.execute(
            """
            SELECT command_id, attempts, delivered_at IS NOT NULL, run_id, last_error
            FROM workflow_bridge.deliveries WHERE signal_kind IS NOT DISTINCT FROM %s
            """,
            (kind,),
        ).fetchall()
    assert len(rows) == 1
    return rows[0]


def expire(db, command_id):
    # Advance only the relay lease in this disposable DB, not workflow time.
    with connect(db.admin) as conn:
        conn.execute(
            "UPDATE workflow_bridge.deliveries SET retry_at=now() WHERE command_id=%s",
            (command_id,),
        )


async def lose_ack(db, worker, monkeypatch, kind):
    captured = []

    async def crash(_engine, claim, *, run_id, error):
        assert run_id and not error
        captured.append((claim, run_id))
        raise ConnectionError("process lost after Temporal RPC, before SQL ACK")

    with monkeypatch.context() as patch:
        patch.setattr(relay, "finish_claim", crash)
        with pytest.raises(ConnectionError, match="before SQL ACK"):
            await worker.deliver_one()
    ((claim, run_id),) = captured
    assert delivery(db, kind) == (claim.command_id, 1, False, None, None)
    assert await worker.deliver_one() is None
    expire(db, claim.command_id)
    restarted = relay.Relay(worker.engine, worker.client, worker.task_queue)
    if kind is None:
        # ACKing the start immediately makes the queued cancellation eligible.
        assert await restarted.deliver_one() == "DELIVERED"
    else:
        outcomes = await asyncio.gather(restarted.deliver_one(), worker.deliver_one())
        assert outcomes.count("DELIVERED") == 1 and outcomes.count(None) == 1
        assert await restarted.deliver_one() is None
    assert not await postgres.finish_claim(worker.engine, claim, error="REJECTED")
    assert delivery(db, kind) == (claim.command_id, 2, True, run_id, None)
    return claim.command_id, run_id


def goal_request(api, db):
    headers = workflow_auth(db)
    project = str(db.project_a)
    draft = api.post(
        "/api/v1/intent-drafts",
        headers=headers,
        json={"project_id": project, "owner_words": "Review my demo repo, do not deploy."},
    )
    assert draft.status_code == 201
    return {
        "headers": {**headers, "Idempotency-Key": str(uuid4())},
        "json": {"project_id": project, "draft_id": draft.json()["id"], "expected_version": 1},
    }


@pytest.mark.gate("P04-T06")
def test_goal_and_command_rollback_together(workflow_database, monkeypatch):
    append = postgres.append_start

    async def crash_after_both_writes(conn, goal_id):
        await append(conn, goal_id)
        raise RuntimeError("before goal transaction commit")

    monkeypatch.setattr(postgres, "append_start", crash_after_both_writes)
    db = workflow_database
    app = create_app(db.settings, db.gateway)
    with TestClient(app) as api:
        response = api.post("/api/v1/goals", **goal_request(api, db))
        assert response.status_code == 500
        assert app.state.progress.poll() is None
    with connect(workflow_database.admin) as conn:
        assert conn.execute("""
            SELECT (SELECT count(*) FROM goals.goals),
                   (SELECT count(*) FROM workflow_bridge.command_outbox),
                   (SELECT count(*) FROM workflow_bridge.deliveries)
            """).fetchone() == (0, 0, 0)


@pytest.mark.gate("P04-T06")
@pytest.mark.gate("P04-T10")
def test_lost_start_and_signal_ack_with_dropped_hints(
    workflow_database, temporal_address, monkeypatch, record_property
):
    db = workflow_database
    app = create_app(db.settings, db.gateway)
    kwargs = {"params": {"project_id": str(db.project_a)}, "headers": workflow_auth(db)}
    with TestClient(app) as api:
        request = goal_request(api, db)
        created = api.post("/api/v1/goals", **request)
        assert created.status_code == 202
        assert api.post("/api/v1/goals", **request).json() == created.json()
        goal_id = UUID(created.json()["goal_id"])
        start_id, attempts, delivered, _, _ = delivery(db, None)
        assert attempts == 0 and not delivered
        url = f"/api/v1/goals/{goal_id}"
        original = api.get(f"{url}/workflow", **kwargs).json()
        cancel = {"expected_version": original["version"]}
        result = api.post(f"{url}/cancel", **kwargs, json=cancel)
        assert result.status_code == 202
        assert api.post(f"{url}/cancel", **kwargs, json=cancel).json() == result.json()
        current = api.get(f"{url}/workflow", **kwargs).json()
        assert current["status"] == "CANCEL_REQUESTED"
        # Real post-commit hints only: idempotent HTTP retries did not republish.
        commit_hint, cancel_hint = app.state.progress.poll(), app.state.progress.poll()
        assert app.state.progress.poll() is None
        assert commit_hint.goal_id == cancel_hint.goal_id == goal_id
        assert commit_hint.observed_version == original["version"]
        assert cancel_hint.observed_version == current["version"]
        bus = BoundedProgressBus(capacity=2)
        assert bus.publish(cancel_hint) and bus.publish(commit_hint)
        assert not bus.publish(cancel_hint) and bus.dropped == 1
        assert bus.poll().observed_version < bus.poll().observed_version

    async def execute():
        client = await Client.connect(temporal_address)
        engine = create_async_engine(db.relay.url(), hide_parameters=True)
        try:
            worker = relay.Relay(engine, client, f"relay-test-{goal_id}")
            # The cancel command exists but cannot run until start has been confirmed.
            assert delivery(db, "cancel")[1] == 0
            command, run_id = await lose_ack(db, worker, monkeypatch, None)
            assert command == start_id
            signal_id, signal_run = await lose_ack(db, worker, monkeypatch, "cancel")
            assert signal_run == run_id
            handle = client.get_workflow_handle(f"goal:{goal_id}")
            desc = await handle.describe()
            assert desc.run_id == run_id and desc.workflow_type == WORKFLOW_NAME
            assert await desc.memo_value("start_command") == str(start_id)
            events = [event async for event in handle.fetch_history_events()]
            starts = [
                e for e in events if e.HasField("workflow_execution_started_event_attributes")
            ]
            assert len(starts) == 1
            signals = [
                e.workflow_execution_signaled_event_attributes
                for e in events
                if e.HasField("workflow_execution_signaled_event_attributes")
            ]
            assert len(signals) == 1 and signals[0].signal_name == COMMAND_SIGNAL
            record_property("reconciled_run_id", run_id)
            record_property("workflow_id", desc.id)
            record_property("start_events", len(starts))
            record_property("signal_events", len(signals))
            assert await client.data_converter.decode(signals[0].input.payloads) == [str(signal_id)]
        finally:
            await engine.dispose()

    asyncio.run(execute())
    with TestClient(create_app(db.settings, db.gateway)) as api:
        assert api.get(f"{url}/workflow", **kwargs).json() == current


@pytest.mark.gate("P04-T06")
def test_foreign_execution_is_neither_adopted_nor_replaced(
    workflow_database, workflow_goal, temporal_address
):
    db, goal_id = workflow_database, workflow_goal

    async def execute():
        client = await Client.connect(temporal_address)
        engine = create_async_engine(db.relay.url(), hide_parameters=True)
        queue = f"relay-test-{goal_id}"
        try:
            foreign = await client.start_workflow(
                WORKFLOW_NAME, str(goal_id), id=f"goal:{goal_id}", task_queue=queue
            )
            worker = relay.Relay(engine, client, queue)
            assert await worker.deliver_one() == "CONFLICT"
            command_id, attempts, delivered, run_id, error = delivery(db, None)
            assert (attempts, delivered, run_id, error) == (1, False, None, "CONFLICT")
            expire(db, command_id)
            assert await worker.deliver_one() is None
            assert (await foreign.describe()).run_id == foreign.result_run_id
        finally:
            await engine.dispose()

    asyncio.run(execute())


@pytest.mark.gate("P04-T03")
@pytest.mark.parametrize(
    ("status", "expected", "limit"),
    [(RPCStatusCode.UNAVAILABLE, "EXHAUSTED", 8), (RPCStatusCode.PERMISSION_DENIED, "REJECTED", 1)],
)
def test_retry_budget_and_redacted_failure(
    workflow_database, workflow_goal, status, expected, limit
):
    class Unavailable:
        async def start_workflow(self, *args, **kwargs):
            raise RPCError("secret must not be persisted", status, b"")

    db = workflow_database

    async def execute():
        engine = create_async_engine(db.relay.url(), hide_parameters=True)
        try:
            worker = relay.Relay(engine, Unavailable())
            command_id = delivery(db, None)[0]
            for count in range(1, limit + 1):
                error = expected if count == limit else "TRANSIENT"
                assert await worker.deliver_one() == error
                assert delivery(db, None) == (command_id, count, False, None, error)
                assert await worker.deliver_one() is None
                expire(db, command_id)
            assert await worker.deliver_one() is None
        finally:
            await engine.dispose()

    asyncio.run(execute())
