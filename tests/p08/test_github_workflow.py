"""P08: real loopback workers, isolated build/review, MinIO and independent fake Git reader."""

import asyncio
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from conftest import create_runtime_goal
from fastapi.testclient import TestClient
from p05.test_workflow_publication import answer, cancel, decide_by_api, query
from p05_support import command, scoped
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client
from temporalio.worker import Replayer

from buddy.artifact_service import ArtifactService
from buddy.gateway.app import create_app
from buddy.policy.canonical import expected_receipt, parse_action
from buddy.workflows.contracts import EXECUTOR_QUEUE
from buddy.workflows.goal_workflow import GoalWorkflow
from buddy.workflows.relay import Relay, workflow_id
from common.runtime_fixture import PATCH_BYTES, PATCH_DIGEST
from executor.service import Executor
from executor.worker import build_worker as build_executor
from fixture_launcher import DockerSandbox
from fixture_launcher.worker import build_fixture_worker
from integrations.fake_provider import FakeMode, FakeProvider
from integrations.github.objects import BASE_SHA, COMMIT_SHA
from integrations.github.reconcile import BRANCH, PULL, GitReadback
from integrations.github.write_adapter import GitWriteAdapter

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.security]


@asynccontextmanager
async def workers(db, store, address, *, mode=FakeMode.SUCCESS, provider=None):
    goal = await asyncio.to_thread(create_runtime_goal, db)
    client = await Client.connect(address, identity="sealed-p08-workflow")
    bridge = create_async_engine(db.relay.url(), hide_parameters=True)
    core = create_async_engine(db.worker.url(), hide_parameters=True)
    private = create_async_engine(db.executor.url(), hide_parameters=True)
    try:
        relay = Relay(bridge, client, f"p06-fixture-{uuid4()}")
        worker = await build_fixture_worker(
            client,
            core,
            await DockerSandbox.build(),
            task_queue=relay.task_queue,
            artifacts=ArtifactService(core, store),
            github=GitReadback(db.github_reader.url()),
            require_plan_claims=False,
        )
        executor = Executor(
            private,
            FakeProvider(db.provider.url()),
            github=provider or GitWriteAdapter(db.provider.url(), mode),
        )
        assert await relay.deliver_one() == "DELIVERED"
        handle = client.get_workflow_handle(workflow_id(goal))
        async with asyncio.timeout(100), build_executor(client, executor), worker:
            yield goal, relay, handle
    finally:
        await private.dispose()
        await core.dispose()
        await bridge.dispose()


async def wait_for(handle, *, previous=None, question=False):
    async with asyncio.timeout(45):
        while True:
            snapshot = await handle.query("snapshot")
            if snapshot["phase"] == "WAITING_OWNER":
                if question and snapshot["wait_reason"] == "QUESTION":
                    return UUID(snapshot["question_id"])
                if (
                    not question
                    and snapshot["wait_reason"] == "ACTION_APPROVAL"
                    and snapshot["action_id"]
                    and snapshot["action_id"] != str(previous)
                ):
                    return UUID(snapshot["action_id"])
            assert snapshot["phase"] not in {
                "FAILED",
                "REQUIRES_REVIEW",
                "COMPLETED",
                "PARTIAL",
                "CANCELLED",
            }, snapshot
            await asyncio.sleep(0.08)


def preview(db, key):
    with TestClient(create_app(db.settings, db.gateway)) as api:
        view = api.get(f"/api/v1/actions/{key}", **scoped(db))
        assert view.status_code == 200
        return view.json()


def decision(db, key, *, stale_hash=None, revoke=False):
    data = command(preview(db, key), "revoke" if revoke else "approve")
    if stale_hash:
        data["action_hash"] = stale_hash
    with TestClient(create_app(db.settings, db.gateway)) as api:
        options = scoped(db)
        options["headers"]["Idempotency-Key"] = str(uuid4())
        route = "revoke" if revoke else "approval"
        response = api.post(f"/api/v1/actions/{key}/{route}", json=data, **options)
        assert response.status_code == (409 if stale_hash else 202)


async def approve(db, relay, key):
    approval = await asyncio.to_thread(decide_by_api, db, key)
    assert await relay.deliver_one() == "DELIVERED"
    return approval


async def first_stage(db, relay, handle):
    key = await wait_for(handle)
    view = preview(db, key)
    assert view["state"] == "NEEDS_APPROVAL"
    assert view["action"]["payload"] == {
        "operation": BRANCH,
        "installation_id": "installation-a",
        "repository_id": "demo-a",
        "branch": f"buddy/{UUID(view['action']['goal_id']).hex}/r1",
        "base_sha": BASE_SHA,
        "commit_sha": COMMIT_SHA,
        "artifact_sha256": PATCH_DIGEST,
    }
    assert query(db, "SELECT id FROM policy.action_proposals") == [(key,)]
    assert not query(db, "SELECT action_id FROM executor.action_ledger")
    assert not query(db, "SELECT action_id FROM fake_provider.github_effects")
    grant = await approve(db, relay, key)
    pull = await wait_for(handle, previous=key)
    assert pull != key
    assert query(db, "SELECT action_id,id FROM policy.approvals") == [(key, grant)]
    assert query(db, "SELECT action_id,operation,commit_sha FROM fake_provider.github_effects") == [
        (key, BRANCH, COMMIT_SHA)
    ]
    assert query(db, "SELECT action_id,receipt_digest FROM executor.github_receipts") == [
        (key, expected_receipt(parse_action(view["action"])))
    ]
    second = preview(db, pull)
    assert second["action_hash"] != view["action_hash"] and second["state"] == "NEEDS_APPROVAL"
    payload = second["action"]["payload"]
    assert (
        payload["operation"],
        payload["head_branch"],
        payload["head_sha"],
        payload["base_sha"],
    ) == (PULL, view["action"]["payload"]["branch"], COMMIT_SHA, BASE_SHA)
    return key, pull


@pytest.mark.chaos
@pytest.mark.gate("P08-T02")
@pytest.mark.gate("P08-T03")
def test_two_exact_grants_and_recovered_receipts(
    github_database, encrypted_blobs, temporal_address, record_property
):
    db = github_database

    async def scenario():
        async with workers(
            db, encrypted_blobs, temporal_address, mode=FakeMode.COMMIT_THEN_TIMEOUT
        ) as (goal, relay, handle):
            branch, pull = await first_stage(db, relay, handle)
            old_hash = preview(db, branch)["action_hash"]
            await asyncio.to_thread(decision, db, pull, stale_hash=old_hash)
            assert query(db, "SELECT action_id FROM policy.approvals") == [(branch,)]
            await approve(db, relay, pull)
            assert await handle.result(follow_runs=False) == "COMPLETED"
            with TestClient(create_app(db.settings, db.gateway)) as client:
                result = client.get(f"/api/v1/goals/{goal}/verification", **scoped(db))
                assert result.status_code == 200
                data = result.json()
            assert data["status"] == "COMPLETED"
            assert [x["label"] for x in data["outcomes"]] == ["success", "success"]
            assert [x["action_id"] for x in data["receipts"]] == [str(branch), str(pull)]
            assert len({x["artifact_id"] for x in data["receipts"]}) == 1
            for ref in data["receipts"]:
                action = preview(db, ref["action_id"])
                assert ref["action_hash"] == action["action_hash"]
                assert ref["receipt_digest"] == expected_receipt(parse_action(action["action"]))
                record_property(ref["operation"] + "_hash", ref["action_hash"])
                record_property(ref["operation"] + "_receipt", ref["receipt_digest"])
            assert query(
                db,
                """
                SELECT e.operation,e.action_id,l.state,l.attempt_no,l.reconcile_count,e.commit_sha
                  FROM fake_provider.github_effects e
                  JOIN executor.action_ledger l USING (action_id,action_hash,receipt_digest,fence)
                  JOIN policy.approvals a ON a.id=l.approval_id AND a.action_hash=l.action_hash
                 ORDER BY l.fence
            """,
            ) == [
                (BRANCH, branch, "SUCCEEDED", 1, 1, COMMIT_SHA),
                (PULL, pull, "SUCCEEDED", 1, 1, COMMIT_SHA),
            ]
            history = await handle.fetch_history()
            assert (
                await Replayer(workflows=[GoalWorkflow]).replay_workflow(history)
            ).replay_failure is None
            protected = [
                e.activity_task_scheduled_event_attributes
                for e in history.events
                if e.HasField("activity_task_scheduled_event_attributes")
                and e.activity_task_scheduled_event_attributes.task_queue.name == EXECUTOR_QUEUE
            ]
            assert [e.activity_type.name for e in protected] == [
                "execute_action",
                "reconcile_action",
            ] * 2
            assert [e.input.payloads[0].data for e in protected] == [
                f'"{key}"'.encode() for key in (branch, branch, pull, pull)
            ]
            wire = b"".join(e.SerializeToString() for e in history.events)
            for value in (
                PATCH_BYTES,
                b"calc.py",
                b"Review verified fixture patch",
                COMMIT_SHA.encode(),
            ):
                assert value not in wire
            record_property("history_events_replayed", len(history.events))
            record_property("sealed_commit", COMMIT_SHA)
            record_property("independent_grants", 2)
            record_property("writes_after_two_lost_acks", 2)

    asyncio.run(scenario())


def set_base(db, base):
    assert query(
        db,
        """
         UPDATE fake_provider.github_bases SET base_sha=%s
          WHERE repository_id='demo-a' RETURNING base_sha
    """,
        base,
    ) == [(base,)]


@pytest.mark.gate("P08-T04")
@pytest.mark.gate("P08-T11")
@pytest.mark.parametrize("stop", ["decline", "cancel", "revoke", "moved"])
def test_branch_is_never_rolled_back(
    github_database, encrypted_blobs, temporal_address, record_property, stop
):
    db = github_database

    async def scenario():
        async with workers(db, encrypted_blobs, temporal_address) as (goal, relay, handle):
            branch, pull = await first_stage(db, relay, handle)
            original = query(db, "SELECT * FROM fake_provider.github_effects")
            if stop == "decline":
                await asyncio.to_thread(decide_by_api, db, pull, "decline")
            elif stop == "cancel":
                await asyncio.to_thread(cancel, db, goal)
            else:
                # Do not deliver the approval wake yet. Revocation/base drift
                # commits before the worker gets to revalidate the exact grant.
                await asyncio.to_thread(decide_by_api, db, pull)
                if stop == "revoke":
                    await asyncio.to_thread(decision, db, pull, revoke=True)
                else:
                    set_base(db, "3" * 40)
            assert await relay.deliver_one() == "DELIVERED"
            assert await handle.result(follow_runs=False) == "PARTIAL"
            assert query(db, "SELECT status FROM goals.goals WHERE id=%s", goal) == [("PARTIAL",)]
            assert query(db, "SELECT action_id FROM executor.github_receipts") == [(branch,)]
            assert query(db, "SELECT action_id FROM executor.action_ledger") == [(branch,)]
            assert query(db, "SELECT * FROM fake_provider.github_effects") == original
            assert (
                preview(db, pull)["state"]
                == {
                    "cancel": "INVALIDATED",
                    "moved": "INVALIDATED",
                    "revoke": "REVOKED",
                    "decline": "DENIED",
                }[stop]
            )
            record_property("known_branch_effects", 1)
            record_property("pr_calls_after_" + stop, 0)

    asyncio.run(scenario())


@pytest.mark.gate("P08-T08")
@pytest.mark.parametrize("late", [False, True])
def test_changed_base_replans_and_forbids_the_old_approval(
    github_database, encrypted_blobs, temporal_address, record_property, late
):
    db = github_database

    class MoveAtPreflight(GitWriteAdapter):
        async def execute(self, action, *args):
            if late and action.plan_revision == 1:
                set_base(db, "1" * 40)
            return await super().execute(action, *args)

    async def scenario():
        provider = MoveAtPreflight(db.provider.url())
        async with workers(db, encrypted_blobs, temporal_address, provider=provider) as (
            goal,
            relay,
            handle,
        ):
            original = await wait_for(handle)
            old = preview(db, original)
            await asyncio.to_thread(decide_by_api, db, original)
            if not late:
                set_base(db, "1" * 40)
            assert await relay.deliver_one() == "DELIVERED"
            question = await wait_for(handle, question=True)
            assert preview(db, original)["state"] == "INVALIDATED"
            assert query(
                db, "SELECT revision,status FROM plans.plan_revisions ORDER BY revision"
            ) == [(1, "SUPERSEDED"), (2, "ACTIVE")]
            assert query(db, "SELECT id FROM policy.action_proposals") == [(original,)]
            expected_ledger = [(original, "FAILED_DEFINITE", False)] if late else []
            assert (
                query(db, "SELECT action_id,state,retryable FROM executor.action_ledger")
                == expected_ledger
            )
            assert not query(db, "SELECT action_id FROM fake_provider.github_effects")
            # A restored source still needs fresh tests, a new immutable action,
            # and an exact owner approval. Reaffirming scope is not that approval.
            set_base(db, BASE_SHA)
            await asyncio.to_thread(answer, db, question)
            assert await relay.deliver_one() == "DELIVERED"
            new = await wait_for(handle, previous=original)
            view = preview(db, new)
            assert view["action"]["plan_revision"] == 2
            assert view["action_hash"] != old["action_hash"]
            assert view["action"]["payload"]["branch"].endswith("/r2")
            assert query(
                db,
                "SELECT revision,count(*) FROM tasks.task_results WHERE verified GROUP BY revision ORDER BY revision",
            ) == [(1, 2), (2, 2)]
            await asyncio.to_thread(decision, db, new, stale_hash=old["action_hash"])
            assert (
                query(db, "SELECT action_id,state,retryable FROM executor.action_ledger")
                == expected_ledger
            )
            await approve(db, relay, new)
            pull = await wait_for(handle, previous=new)
            await approve(db, relay, pull)
            assert await handle.result(follow_runs=False) == "COMPLETED"
            assert query(
                db, "SELECT action_id FROM fake_provider.github_effects ORDER BY fence"
            ) == [(new,), (pull,)]
            assert query(db, "SELECT DISTINCT revision FROM executor.github_receipts") == [(2,)]
            record_property("superseded_hash", old["action_hash"])
            record_property("replacement_hash", view["action_hash"])
            record_property("writes_with_stale_grant", 0)

    asyncio.run(scenario())


@pytest.mark.chaos
@pytest.mark.gate("P08-T11")
@pytest.mark.parametrize(
    "mode,expected",
    [
        (FakeMode.UNKNOWN, "REQUIRES_REVIEW"),
        (FakeMode.COMMIT_THEN_TIMEOUT, "PARTIAL"),
    ],
)
@pytest.mark.gate("P13-T03")
def test_cancel_during_uncertainty_only_reconciles(
    github_database, encrypted_blobs, temporal_address, mode, expected, record_property
):
    db = github_database
    entered, proceed = asyncio.Event(), asyncio.Event()

    class Paused(GitWriteAdapter):
        async def reconcile(self, *args):
            entered.set()
            await proceed.wait()
            return await super().reconcile(*args)

    async def scenario():
        provider = Paused(db.provider.url(), mode)
        async with workers(db, encrypted_blobs, temporal_address, provider=provider) as (
            goal,
            relay,
            handle,
        ):
            branch = await wait_for(handle)
            await approve(db, relay, branch)
            await asyncio.wait_for(entered.wait(), 10)
            try:
                assert query(db, "SELECT status FROM goals.goals") == [("UNCERTAIN",)]
                assert (await handle.query("snapshot"))["phase"] == "UNCERTAIN"
                assert query(db, "SELECT action_id,state FROM executor.action_ledger") == [
                    (branch, "RECONCILING")
                ]
                # The owner instruction is durable before any signal is delivered.
                await asyncio.to_thread(cancel, db, goal)
            finally:
                proceed.set()
            assert await handle.result(follow_runs=False) == expected
            assert query(db, "SELECT status FROM goals.goals") == [(expected,)]
            assert query(db, "SELECT id FROM policy.action_proposals") == [(branch,)]
            assert query(db, "SELECT action_id,attempt_no FROM executor.action_attempts") == [
                (branch, 1)
            ]
            ledger = query(db, "SELECT state,reconcile_count FROM executor.action_ledger")
            if mode == FakeMode.UNKNOWN:
                assert ledger == [("MANUAL_REVIEW", 2)]
                assert not query(db, "SELECT action_id FROM executor.github_receipts")
            else:
                assert ledger == [("SUCCEEDED", 1)]
                assert query(db, "SELECT action_id FROM executor.github_receipts") == [(branch,)]
            record_property("outcome_after_cancel", expected)
            record_property("executor_send_attempts", 1)
            record_property("reconciliation_reads", ledger[0][1])

    asyncio.run(scenario())


@pytest.mark.gate("P08-T08")
def test_changed_context_invalidates_grant_before_release(
    github_database, encrypted_blobs, temporal_address, record_property
):
    db = github_database

    async def scenario():
        async with workers(db, encrypted_blobs, temporal_address) as (goal, relay, handle):
            branch = await wait_for(handle)
            await asyncio.to_thread(decide_by_api, db, branch)
            # The owner adds material evidence after authorization but before
            # the wake. Reusing a grant against the new context is forbidden.
            with TestClient(create_app(db.settings, db.gateway)) as client:
                response = client.post(
                    f"/api/v1/projects/{db.project_a}/facts",
                    headers=scoped(db)["headers"],
                    json={"topic": "demo", "content": "demo fixture now needs a fresh review"},
                )
                assert response.status_code == 201
            assert await relay.deliver_one() == "DELIVERED"
            assert await handle.result(follow_runs=False) == "REQUIRES_REVIEW"
            assert preview(db, branch)["state"] == "INVALIDATED"
            assert query(db, "SELECT status FROM goals.goals WHERE id=%s", goal) == [
                ("REQUIRES_REVIEW",)
            ]
            assert not query(db, "SELECT action_id FROM executor.action_ledger")
            assert not query(db, "SELECT action_id FROM fake_provider.github_effects")
            record_property("stale_context_dispatches", 0)

    asyncio.run(scenario())
