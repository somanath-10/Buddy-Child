"""Private real Temporal + Postgres. No direct wakeup is ever owner consent."""

import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from alembic import command as alembic
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from fastapi.testclient import TestClient
from p05_support import command, scoped
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client
from temporalio.worker import Replayer

from buddy.gateway.app import create_app
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import COMMAND_SIGNAL, EXECUTOR_QUEUE, FinishRequest, TaskRequest
from buddy.workflows.goal_workflow import GoalWorkflow
from buddy.workflows.relay import Relay, workflow_id
from buddy.workflows.worker import build_worker, fake_publish
from executor.service import Executor
from executor.worker import build_worker as build_executor
from integrations.fake_provider import FakeMode, FakeProvider


def query(db, sql, *params):
    with connect(db.admin) as conn:
        return conn.execute(sql, params).fetchall()


def answer(db, question_id, choice="continue"):
    with TestClient(create_app(db.settings, db.gateway)) as api:
        path = f"/api/v1/questions/{question_id}"
        options = scoped(db)
        question = api.get(path, **options).json()
        options["headers"]["Idempotency-Key"] = str(uuid4())
        response = api.post(
            path + "/answer",
            **options,
            json={
                "expected_version": question["version"],
                "decision_digest": question["decision_digest"],
                "response_kind": "choice",
                "choice_id": choice,
            },
        )
        assert response.status_code == 202
        return UUID(response.json()["answer_id"])


def decide_by_api(db, action_id, decision="approve", expected=202):
    # No calls into the workflow or Activities. The only wakeup is the SQL relay.
    with TestClient(create_app(db.settings, db.gateway)) as api:
        path = f"/api/v1/actions/{action_id}"
        options = scoped(db)
        preview = api.get(path, **options)
        assert preview.status_code == 200
        data = command(preview.json(), decision)
        options["headers"]["Idempotency-Key"] = str(uuid4())
        response = api.post(path + "/approval", json=data, **options)
        assert response.status_code == expected, response.text
        return UUID(data["approval_id"])


async def waiting(handle, reason, signals=0):
    async with asyncio.timeout(18):
        while True:
            snap = await handle.query("snapshot")
            if (
                snap["phase"] == "WAITING_OWNER"
                and snap["wait_reason"] == reason
                and snap["signal_count"] >= signals
            ):
                return snap
            assert snap["phase"] not in {"FAILED", "REQUIRES_REVIEW", "COMPLETED", "PARTIAL"}, snap
            await asyncio.sleep(0.05)


@asynccontextmanager
async def stack(db, goal, address, mode=FakeMode.SUCCESS, *, provider=None):
    queue = f"p05-goals-{uuid4()}"
    client = await Client.connect(address, identity="fixture-p05")
    core = create_async_engine(db.worker.url(), hide_parameters=True)
    bridge = create_async_engine(db.relay.url(), hide_parameters=True)
    private = create_async_engine(db.executor.url(), hide_parameters=True)
    relay = Relay(bridge, client, queue)
    try:
        async with (
            asyncio.timeout(50),
            build_executor(
                client, Executor(private, provider or FakeProvider(db.provider.url(), mode))
            ),
        ):
            assert await relay.deliver_one() == "DELIVERED"
            handle = client.get_workflow_handle(workflow_id(goal))

            def worker(**opts):
                return build_worker(
                    client, GoalActivities(core, fixture=FixtureBehavior(**opts)), task_queue=queue
                )

            yield relay, handle, worker
    finally:
        await private.dispose()
        await bridge.dispose()
        await core.dispose()


@pytest.mark.unit
@pytest.mark.security
@pytest.mark.gate("P05-T01")
def test_publish_requires_explicit_local_opt_in(monkeypatch):
    key = "BUDDY_WORKFLOW_FAKE_PUBLISH"
    monkeypatch.delenv(key, raising=False)
    assert not fake_publish() and not FixtureBehavior().fake_publish
    monkeypatch.setenv(key, "true")
    assert fake_publish()
    for invalid in ("1", "publish", "True", "TRUE", " true", ""):
        monkeypatch.setenv(key, invalid)
        with pytest.raises(RuntimeError, match="INVALID_FAKE_PUBLISH_SETTING"):
            fake_publish()


@pytest.mark.integration
@pytest.mark.chaos
@pytest.mark.gate("P05-T02")
@pytest.mark.gate("P05-T05")
@pytest.mark.gate("P05-T12")
def test_two_distinct_durable_waits_and_one_exact_effect(
    action_database, temporal_address, record_property
):
    db = action_database
    goal = create_workflow_goal(db)

    async def run():
        async with stack(db, goal, temporal_address, FakeMode.COMMIT_THEN_TIMEOUT) as (
            relay,
            handle,
            worker,
        ):
            run_id = (await handle.describe()).run_id
            async with worker(fake_publish=True, ask_owner=True):
                first = await waiting(handle, "QUESTION")
                assert first["question_id"] and not first["action_id"]
                assert not query(db, "SELECT id FROM policy.action_proposals")
                answer_id = await asyncio.to_thread(answer, db, first["question_id"])
                assert await relay.deliver_one() == "DELIVERED"
                second = await waiting(handle, "ACTION_APPROVAL", signals=1)
                key = UUID(second["action_id"])
                assert not second["question_id"] and answer_id != key
                # Early, duplicate and fabricated references grant nothing.
                await handle.signal(COMMAND_SIGNAL, str(answer_id))
                await handle.signal(COMMAND_SIGNAL, str(answer_id))
                await handle.signal(COMMAND_SIGNAL, str(uuid4()))
                again = await waiting(handle, "ACTION_APPROVAL", signals=3)
                assert again["action_id"] == str(key)
                assert query(
                    db, "SELECT task_id FROM tasks.task_results WHERE verified ORDER BY task_id"
                ) == [("inspect",), ("verify",)]
                assert not query(db, "SELECT id FROM policy.approvals")
                assert not query(db, "SELECT action_id FROM executor.action_ledger")
                assert query(db, "SELECT state FROM policy.action_proposals") == [
                    ("NEEDS_APPROVAL",)
                ]
                assert query(
                    db, "SELECT template,priority FROM notifier.outbox ORDER BY template"
                ) == [("action_approval", "P0"), ("owner_question", "P0")]
            # The worker is offline. Neither an approval nor a delivered
            # signal can reserve the target or move this goal on its own.
            approval = await asyncio.to_thread(decide_by_api, db, key)
            assert await relay.deliver_one() == "DELIVERED"
            assert query(db, "SELECT status FROM goals.goals") == [("WAITING_OWNER",)]
            assert not query(db, "SELECT action_id FROM executor.action_ledger")
            [(command_id,)] = query(
                db, "SELECT id FROM workflow_bridge.command_outbox WHERE subject_ref=%s", approval
            )
            async with worker():
                assert await handle.result(follow_runs=False) == "COMPLETED"
            assert (await handle.describe()).run_id == run_id
            history = await handle.fetch_history()
            assert (
                await Replayer(workflows=[GoalWorkflow]).replay_workflow(history)
            ).replay_failure is None
            events = [
                e.activity_task_scheduled_event_attributes
                for e in history.events
                if e.HasField("activity_task_scheduled_event_attributes")
            ]
            operations = [e for e in events if e.task_queue.name == EXECUTOR_QUEUE]
            assert [e.activity_type.name for e in operations] == [
                "execute_action",
                "reconcile_action",
            ]
            for op in operations:
                assert await relay.client.data_converter.decode(op.input.payloads) == [str(key)]
                assert op.retry_policy.maximum_attempts == 1
            signals = [
                e.workflow_execution_signaled_event_attributes
                for e in history.events
                if e.HasField("workflow_execution_signaled_event_attributes")
            ]
            assert await relay.client.data_converter.decode(signals[-1].input.payloads) == [
                str(command_id)
            ]
            [(digest, external, receipt)] = query(
                db,
                """SELECT action_hash,external_ref,receipt_digest FROM executor.action_ledger
                WHERE state='SUCCEEDED' AND action_id=%s AND approval_id=%s AND attempt_no=1 AND reconcile_count=1""",
                key,
                approval,
            )
            assert external == f"fake_publish:{key}"
            assert (
                receipt == sha256(f"fake_publish:v1\0{key}\0demo-a\0{digest}".encode()).hexdigest()
            )
            assert query(
                db,
                "SELECT action_id,target_key,action_hash,receipt_digest FROM fake_provider.effects",
            ) == [(key, "demo-a", digest, receipt)]
            assert digest not in history.to_json() and str(approval) not in history.to_json()
            record_property("distinct_wait_reasons", "QUESTION -> ACTION_APPROVAL")
            record_property(
                "after_worker_restart", "one dispatch, UNKNOWN, one read, exact receipt, COMPLETED"
            )
            record_property("replayed_history_events", len(history.events))

    asyncio.run(run())


@pytest.mark.integration
@pytest.mark.gate("P05-T08")
@pytest.mark.parametrize("response", ["decline", "expire"])
def test_unapproved_work_never_completes_or_sends(action_database, temporal_address, response):
    db = action_database
    goal = create_workflow_goal(db)

    async def run():
        async with stack(db, goal, temporal_address) as (relay, handle, worker):
            async with worker(
                fake_publish=True, approval_ttl_seconds=2 if response == "expire" else 300
            ):
                snap = await waiting(handle, "ACTION_APPROVAL")
                key = UUID(snap["action_id"])
                if response == "decline":
                    await asyncio.to_thread(decide_by_api, db, key, "decline")
                    assert await relay.deliver_one() == "DELIVERED"
                assert await handle.result() == "PARTIAL"
                assert query(db, "SELECT state FROM policy.action_proposals") == [
                    ("DENIED" if response == "decline" else "EXPIRED",)
                ]
                if response == "expire":
                    await asyncio.to_thread(decide_by_api, db, key, "approve", 410)
                assert not query(db, "SELECT action_id FROM executor.action_ledger")
                assert not query(db, "SELECT action_id FROM fake_provider.effects")
                assert not any(
                    e.activity_task_scheduled_event_attributes.task_queue.name == EXECUTOR_QUEUE
                    for e in (await handle.fetch_history()).events
                )

    asyncio.run(run())


@pytest.mark.integration
@pytest.mark.security
@pytest.mark.gate("P05-T03")
@pytest.mark.gate("P05-T09")
def test_replan_renews_approval_and_completion_requires_receipt(action_database):
    db = action_database
    goal = create_workflow_goal(db)

    async def run():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            gid = str(goal)
            acts = GoalActivities(engine, fixture=FixtureBehavior(fake_publish=True))
            await acts.load_plan(gid)
            # The opt-in survives restarts even before the proposal exists.
            acts = GoalActivities(engine)
            await acts.run_task(TaskRequest(gid, 1, "inspect"))
            assert (await acts.refresh_goal(gid)).action_id is None
            await acts.run_task(TaskRequest(gid, 1, "verify"))
            old = await acts.refresh_goal(gid)
            old_key = UUID(old.action_id)
            await asyncio.to_thread(decide_by_api, db, old_key)
            fresh = await acts.replan(gid, 1)
            assert fresh.revision == 2 and fresh.action_id != old.action_id
            assert fresh.action_state == "NEEDS_APPROVAL" and fresh.wait_reason == "ACTION_APPROVAL"
            assert query(
                db, "SELECT state FROM policy.action_proposals ORDER BY plan_revision"
            ) == [("INVALIDATED",), ("NEEDS_APPROVAL",)]
            await asyncio.to_thread(decide_by_api, db, old_key, "approve", 410)
            await asyncio.to_thread(decide_by_api, db, UUID(fresh.action_id))
            assert (await acts.refresh_goal(gid)).action_state == "APPROVED"
            # Simulated forged executor success hint. No ledger means no proof.
            assert await acts.finish_goal(FinishRequest(gid, 2, "VERIFY")) == "REQUIRES_REVIEW"
            assert not query(db, "SELECT action_id FROM fake_provider.effects")
        finally:
            await engine.dispose()

    asyncio.run(run())


@pytest.mark.integration
@pytest.mark.security
@pytest.mark.gate("P04-T06")
def test_goal_limit_keeps_verified_work_and_fences_an_unsent_approval(action_database):
    """W-W7: the time limit is not a cancel. Verified work ends PARTIAL; nothing is sent."""
    db = action_database
    alembic.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    goal = create_workflow_goal(db)

    async def run():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            gid = str(goal)
            acts = GoalActivities(engine, fixture=FixtureBehavior(fake_publish=True))
            await acts.load_plan(gid)
            await acts.run_task(TaskRequest(gid, 1, "inspect"))
            await acts.run_task(TaskRequest(gid, 1, "verify"))
            key = UUID((await acts.refresh_goal(gid)).action_id)
            await asyncio.to_thread(decide_by_api, db, key)
            assert (await acts.refresh_goal(gid)).action_state == "APPROVED"
            # The goal ran out of time before the approved send was dispatched.
            assert await acts.finish_goal(FinishRequest(gid, 1, "GOAL_LIMIT")) == "PARTIAL"
        finally:
            await engine.dispose()

    asyncio.run(run())
    assert query(db, "SELECT status FROM goals.goals WHERE id=%s", goal) == [("PARTIAL",)]
    assert query(db, "SELECT state FROM policy.action_proposals") == [("INVALIDATED",)]
    assert not query(db, "SELECT action_id FROM executor.action_ledger")
    assert not query(db, "SELECT action_id FROM fake_provider.effects")
    events = [
        event
        for (event,) in query(
            db,
            "SELECT event FROM audit.audit_events WHERE target_id=%s ORDER BY occurred_at",
            goal,
        )
    ]
    assert events.count("goal_limit_reached") == 1
    assert "goal_cancel_requested" not in events


@pytest.mark.integration
@pytest.mark.security
@pytest.mark.gate("P05-T12")
def test_review_only_clarification_vetoes_publication(action_database, temporal_address):
    db = action_database
    goal = create_workflow_goal(db)

    async def run():
        async with stack(db, goal, temporal_address) as (relay, handle, worker):
            async with worker(fake_publish=True, ask_owner=True):
                first = await waiting(handle, "QUESTION")
                await asyncio.to_thread(answer, db, first["question_id"], "review_only")
                assert await relay.deliver_one() == "DELIVERED"
                assert await handle.result() == "PARTIAL"
                assert query(db, "SELECT state FROM policy.action_proposals") == [("DENIED",)]
                assert not query(db, "SELECT action_id FROM executor.action_ledger")
                assert not query(db, "SELECT action_id FROM fake_provider.effects")
                assert not query(
                    db, "SELECT action_id FROM notifier.outbox WHERE action_id IS NOT NULL"
                )

    asyncio.run(run())


def cancel(db, goal):
    with TestClient(create_app(db.settings, db.gateway)) as api:
        path = f"/api/v1/goals/{goal}"
        view = api.get(path + "/workflow", **scoped(db)).json()
        response = api.post(
            path + "/cancel", **scoped(db), json={"expected_version": view["version"]}
        )
        assert response.status_code == 202
        assert query(db, "SELECT status FROM goals.goals") == [("CANCEL_REQUESTED",)]


@pytest.mark.integration
@pytest.mark.chaos
@pytest.mark.gate("P05-T10")
@pytest.mark.parametrize(
    "mode,outcome,cancel_phase",
    [
        (FakeMode.UNKNOWN, "REQUIRES_REVIEW", "dispatch"),
        (FakeMode.COMMIT_THEN_TIMEOUT, "PARTIAL", "dispatch"),
        (FakeMode.COMMIT_THEN_TIMEOUT, "PARTIAL", "reconcile"),
        (FakeMode.TIMEOUT_BEFORE_EFFECT, "PARTIAL", "dispatch"),
    ],
)
def test_inflight_cancel_never_erases_unknown_or_verified_effect(
    action_database, temporal_address, mode, outcome, cancel_phase, record_property
):
    db = action_database
    goal = create_workflow_goal(db)

    class Paused(FakeProvider):
        async def execute(self, *args):
            result = await super().execute(*args)
            entered.set()
            await resume.wait()
            return result

        async def reconcile(self, *args):
            reading.set()
            await release_read.wait()
            return await super().reconcile(*args)

    entered, resume = asyncio.Event(), asyncio.Event()
    reading, release_read = asyncio.Event(), asyncio.Event()

    def assert_uncertain(key):
        with TestClient(create_app(db.settings, db.gateway)) as api:
            projection = api.get(f"/api/v1/goals/{goal}/workflow", **scoped(db))
            assert projection.status_code == 200
            assert projection.json()["status"] == "UNCERTAIN"
            receipt = api.get(f"/api/v1/actions/{key}/receipt", **scoped(db))
            assert receipt.status_code == 200
            assert receipt.json()["state"] == "RECONCILING"
            assert receipt.json()["receipt_digest"] is None

    async def run():
        async with stack(db, goal, temporal_address, provider=Paused(db.provider.url(), mode)) as (
            relay,
            handle,
            worker,
        ):
            async with worker(fake_publish=True):
                pending = await waiting(handle, "ACTION_APPROVAL")
                key = UUID(pending["action_id"])
                await asyncio.to_thread(decide_by_api, db, key)
                assert await relay.deliver_one() == "DELIVERED"
                await asyncio.wait_for(entered.wait(), 10)
                assert query(db, "SELECT state FROM executor.action_ledger") == [("EXECUTING",)]
                if cancel_phase == "dispatch":
                    await asyncio.to_thread(cancel, db, goal)
                    assert await relay.deliver_one() == "DELIVERED"
                resume.set()
                await asyncio.wait_for(reading.wait(), 10)
                try:
                    assert query(db, "SELECT status FROM goals.goals") == [("UNCERTAIN",)]
                    assert (await handle.query("snapshot"))["phase"] == "UNCERTAIN"
                    await asyncio.to_thread(assert_uncertain, key)
                    if cancel_phase == "reconcile":
                        # The command commits while the read is paused. Its relay
                        # need not be running for the workflow to respect it.
                        await asyncio.to_thread(cancel, db, goal)
                    assert query(
                        db,
                        "SELECT goal_id FROM workflow_bridge.deliveries WHERE signal_kind='cancel'",
                    ) == [(goal,)]
                    assert query(db, "SELECT action_id FROM executor.action_attempts") == [(key,)]
                finally:
                    release_read.set()
                assert await handle.result() == outcome
                assert query(db, "SELECT status FROM goals.goals") == [(outcome,)]
                history = await handle.fetch_history()
                sent = sum(
                    e.activity_task_scheduled_event_attributes.activity_type.name
                    == "execute_action"
                    for e in history.events
                )
                assert sent == 1
                if mode == FakeMode.UNKNOWN:
                    assert query(
                        db, "SELECT state,reconcile_count FROM executor.action_ledger"
                    ) == [("MANUAL_REVIEW", 2)]
                    assert query(db, "SELECT quarantined FROM executor.resource_claims") == [
                        (True,)
                    ]
                else:
                    expected = (
                        "FAILED_DEFINITE" if mode == FakeMode.TIMEOUT_BEFORE_EFFECT else "SUCCEEDED"
                    )
                    assert query(
                        db, "SELECT state,reconcile_count FROM executor.action_ledger"
                    ) == [(expected, 1)]
                    assert not query(db, "SELECT resource_key FROM executor.resource_claims")
                record_property("paused_projection", "UNCERTAIN / RECONCILING")
                record_property("cancel_phase", cancel_phase)
                record_property("cancellation_outcome", outcome)
                record_property("inflight_dispatches", sent)

    asyncio.run(run())


@pytest.mark.integration
@pytest.mark.chaos
@pytest.mark.gate("P05-T06")
@pytest.mark.gate("P05-T09")
def test_verified_absence_still_requires_fresh_authority(
    action_database, temporal_address, record_property
):
    db = action_database
    goal = create_workflow_goal(db)

    class LostFirstReply(FakeProvider):
        async def execute(self, *args):
            if not query(db, "SELECT action_id FROM fake_provider.no_effect"):
                return await FakeProvider(
                    db.provider.url(), FakeMode.TIMEOUT_BEFORE_EFFECT
                ).execute(*args)
            return await super().execute(*args)

    async def run():
        async with stack(
            db, goal, temporal_address, provider=LostFirstReply(db.provider.url())
        ) as (relay, handle, worker):
            async with worker(fake_publish=True):
                wait = await waiting(handle, "ACTION_APPROVAL")
                key = UUID(wait["action_id"])
                first = await asyncio.to_thread(decide_by_api, db, key)
                assert await relay.deliver_one() == "DELIVERED"
                async with asyncio.timeout(12):
                    while not query(
                        db,
                        """SELECT 1 FROM executor.action_ledger l CROSS JOIN goals.goals g
                                    WHERE l.state='FAILED_DEFINITE' AND g.status='WAITING_OWNER'""",
                    ):
                        await asyncio.sleep(0.05)
                # Even duplicate approval hints cannot retry the consumed approval.
                await handle.signal(COMMAND_SIGNAL, str(first))
                again = await waiting(handle, "ACTION_APPROVAL", signals=2)
                assert again["action_id"] == str(key)
                assert query(db, "SELECT approval_id FROM executor.action_attempts") == [(first,)]
                assert not query(db, "SELECT action_id FROM fake_provider.effects")
                second = await asyncio.to_thread(decide_by_api, db, key)
                assert first != second and await relay.deliver_one() == "DELIVERED"
                assert await handle.result() == "COMPLETED"
                assert query(
                    db,
                    """SELECT action_id,approval_id,state FROM executor.action_attempts
                                 ORDER BY attempt_no""",
                ) == [(key, first, "FAILED_DEFINITE"), (key, second, "SUCCEEDED")]
                assert query(db, "SELECT action_id FROM fake_provider.effects") == [(key,)]
                record_property(
                    "same_action_after_absence",
                    "two owner approvals; first attempt no effect, second verified",
                )

    asyncio.run(run())
