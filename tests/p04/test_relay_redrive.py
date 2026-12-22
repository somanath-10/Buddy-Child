"""Operator recovery uses only the disposable workflow fixtures and dedicated queues."""

import asyncio
import subprocess
import sys
from uuid import uuid4

import pytest
from alembic import command as migrations
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal, workflow_auth
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

from buddy.gateway.app import create_app
from buddy.module_events.postgres import claim_one, finish_claim
from buddy.workflows.contracts import COMMAND_SIGNAL, START_COMMAND_MEMO, WORKFLOW_NAME
from buddy.workflows.relay import Relay, workflow_id

pytestmark = [pytest.mark.integration, pytest.mark.chaos, pytest.mark.gate("P04-T06")]


def state(db, goal, kind=None):
    with connect(db.admin) as conn:
        return conn.execute(
            """SELECT command_id, attempts, delivered_at IS NOT NULL, run_id, last_error
               FROM workflow_bridge.deliveries
               WHERE goal_id=%s AND signal_kind IS NOT DISTINCT FROM %s""",
            (goal, kind),
        ).fetchone()


def stage(db, command_id, attempts, error):
    # Fast-forward only the synthetic retry budget, never the owner command itself.
    with connect(db.admin) as conn:
        conn.execute(
            """UPDATE workflow_bridge.deliveries
               SET attempts=%s, last_error=%s, retry_at=clock_timestamp()
               WHERE command_id=%s""",
            (attempts, error, command_id),
        )


def test_operator_cli_recovers_only_selected_exhausted_command(
    workflow_database, workflow_goal, temporal_address
):
    db, goal = workflow_database, workflow_goal
    other = create_workflow_goal(db, "b")
    selected, untouched = state(db, goal)[0], state(db, other)[0]
    stage(db, untouched, 8, "EXHAUSTED")

    def invoke(command, *extra):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "buddy.workflows.relay",
                "--redrive-exhausted",
                str(command),
                *extra,
            ],
            env={
                "BUDDY_ENV": "test",
                "BUDDY_DB_HOST": db.relay.host,
                "BUDDY_DB_PORT": str(db.relay.port),
                "BUDDY_DB_NAME": db.relay.name,
                "BUDDY_DB_USER": db.relay.user,
                "BUDDY_DB_PASSWORD": db.relay.password.get_secret_value(),
                "BUDDY_TEMPORAL_ADDRESS": temporal_address,
                "BUDDY_TEMPORAL_TASK_QUEUE": f"operator-{goal}",
            },
            text=True,
            capture_output=True,
            timeout=30,
        )
        return result.returncode, result.stdout.strip()

    assert invoke("*")[0] == invoke(selected, "--check")[0] == 2
    assert invoke(selected, "--redrive-exhausted", str(untouched))[0] == 2
    assert invoke(uuid4()) == invoke(selected) == (1, "NOT_ELIGIBLE")
    assert state(db, goal) == (selected, 0, False, None, None)
    stage(db, selected, 8, "EXHAUSTED")
    assert invoke(selected) == (0, "DELIVERED")
    assert invoke(selected) == (1, "NOT_ELIGIBLE")
    assert state(db, other) == (untouched, 8, False, None, "EXHAUSTED")

    async def verify():
        client = await Client.connect(temporal_address)
        desc = await client.get_workflow_handle(workflow_id(goal)).describe()
        assert await desc.memo_value(START_COMMAND_MEMO) == str(selected)
        assert state(db, goal) == (selected, 9, True, desc.run_id, None)

    asyncio.run(verify())


@pytest.mark.gate("P04-T03")
def test_active_and_spent_claims_are_fenced_even_on_failure(workflow_database, workflow_goal):
    db, goal = workflow_database, workflow_goal
    migrations.upgrade(Config(str(ROOT / "alembic.ini")), "0023_workflow_recovery")
    command = state(db, goal)[0]

    class Offline:
        calls = 0

        async def start_workflow(self, *args, **kwargs):
            self.calls += 1
            raise ConnectionError("never record provider data")

    async def scenario():
        engine = create_async_engine(db.relay.url(), hide_parameters=True)
        offline = Offline()
        relay = Relay(engine, offline)
        try:
            for error in ("CONFLICT", "REJECTED", "TRANSIENT"):
                stage(db, command, 8, error)
                assert await relay.redrive_exhausted(command) == "NOT_ELIGIBLE"
                assert state(db, goal) == (command, 8, False, None, error)
            stage(db, command, 7, "TRANSIENT")
            last = await claim_one(engine)
            assert last.attempts == 8
            assert await relay.redrive_exhausted(command) == "NOT_ELIGIBLE"
            # A crash on the last automatic delivery must not grant a ninth auto attempt.
            stage(db, command, 8, "EXHAUSTED")
            assert await relay.deliver_one() is None
            assert not await finish_claim(engine, last, run_id=str(uuid4()))
            assert await relay.redrive_exhausted(command) == "EXHAUSTED"
            assert state(db, goal) == (command, 9, False, None, "EXHAUSTED")
            # Each further attempt needs its own operator request or the slow lane.
            assert await relay.deliver_one() is None
            assert await relay.recover_stalled() is None
            assert offline.calls == 1
            assert await relay.redrive_exhausted(command) == "EXHAUSTED"
            assert state(db, goal) == (command, 10, False, None, "EXHAUSTED")
            assert offline.calls == 2
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def cancel(db, goal):
    with TestClient(create_app(db.settings, db.gateway)) as api:
        response = api.post(
            f"/api/v1/goals/{goal}/cancel",
            params={"project_id": str(db.project_a)},
            headers=workflow_auth(db),
            json={"expected_version": 1},
        )
        assert response.status_code == 202


@pytest.mark.security
def test_signal_ack_cannot_move_between_runs(workflow_database, workflow_goal):
    db, goal = workflow_database, workflow_goal
    cancel(db, goal)
    command = state(db, goal, "cancel")[0]
    original, other = str(uuid4()), str(uuid4())

    async def scenario():
        engine = create_async_engine(db.relay.url(), hide_parameters=True)
        try:
            start = await claim_one(engine)
            assert await finish_claim(engine, start, run_id=original)
            stage(db, command, 8, "EXHAUSTED")
            signal = await claim_one(engine, redrive=command)
            assert signal.run_id == original
            with pytest.raises(ValueError, match="another run"):
                await finish_claim(engine, signal, run_id=other)
            # Simulate inconsistent local storage between reservation and ACK.
            with connect(db.admin) as conn:
                conn.execute(
                    "UPDATE workflow_bridge.deliveries SET run_id=%s WHERE command_id=%s",
                    (other, start.command_id),
                )
            assert not await finish_claim(engine, signal, run_id=original)
            assert state(db, goal, "cancel") == (command, 9, False, None, "EXHAUSTED")
        finally:
            await engine.dispose()

    asyncio.run(scenario())


@pytest.mark.gate("P04-T10")
def test_lost_final_start_and_cancel_ack_reconcile_same_run(
    workflow_database, workflow_goal, temporal_address, monkeypatch, record_property
):
    db, goal = workflow_database, workflow_goal
    cancel(db, goal)

    async def scenario():
        client = await Client.connect(temporal_address)
        engine = create_async_engine(db.relay.url(), hide_parameters=True)
        relay = Relay(engine, client, f"lost-ack-{goal}")
        handle = client.get_workflow_handle(workflow_id(goal))
        runs = []
        try:

            async def lose_ack(claim):
                runs.append(await send(claim))
                raise TimeoutError

            for kind, method in ((None, "_start"), ("cancel", "_signal")):
                command = state(db, goal, kind)[0]
                stage(db, command, 7, "TRANSIENT")
                send = getattr(relay, method)
                with monkeypatch.context() as patch:
                    patch.setattr(relay, method, lose_ack)
                    assert await relay.deliver_one() == "EXHAUSTED"
                assert state(db, goal, kind) == (command, 8, False, None, "EXHAUSTED")
                assert await relay.deliver_one() is None
                if kind:
                    # An ACK can be lost even when the target has since closed.
                    await handle.terminate("disposable fixture complete")
                results = await asyncio.gather(
                    relay.redrive_exhausted(command), relay.redrive_exhausted(command)
                )
                assert sorted(results) == ["DELIVERED", "NOT_ELIGIBLE"]
                assert state(db, goal, kind) == (command, 9, True, runs[0], None)
            assert runs[0] == runs[1] == (await handle.describe()).run_id
            history = await handle.fetch_history()
            signals = [
                e.workflow_execution_signaled_event_attributes
                for e in history.events
                if e.HasField("workflow_execution_signaled_event_attributes")
            ]
            assert len(signals) == 1 and signals[0].signal_name == COMMAND_SIGNAL
            assert await client.data_converter.decode(signals[0].input.payloads) == [
                str(state(db, goal, "cancel")[0])
            ]
            record_property("manual_redrive_run_id", runs[0])
            record_property("signal_events", len(signals))
        finally:
            await engine.dispose()

    asyncio.run(scenario())


@pytest.mark.security
def test_redrive_never_adopts_matching_memo_with_foreign_input(
    workflow_database, workflow_goal, temporal_address
):
    db, goal = workflow_database, workflow_goal
    command = state(db, goal)[0]
    stage(db, command, 8, "EXHAUSTED")

    async def scenario():
        client = await Client.connect(temporal_address)
        engine = create_async_engine(db.relay.url(), hide_parameters=True)
        relay = Relay(engine, client, f"foreign-{goal}")
        try:
            foreign = await client.start_workflow(
                WORKFLOW_NAME,
                str(uuid4()),
                id=workflow_id(goal),
                task_queue=relay.task_queue,
                memo={START_COMMAND_MEMO: str(command)},
            )
            assert await relay.redrive_exhausted(command) == "CONFLICT"
            assert state(db, goal) == (command, 9, False, None, "CONFLICT")
            assert await relay.redrive_exhausted(command) == "NOT_ELIGIBLE"
            assert (await foreign.describe()).run_id == foreign.result_run_id
        finally:
            await engine.dispose()

    asyncio.run(scenario())
