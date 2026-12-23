"""P07: an exact committed result never substitutes for a fresh artifact read."""

import asyncio
from hashlib import sha256
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from conftest import connect, create_runtime_goal, create_workflow_goal
from fastapi.testclient import TestClient
from p05_support import command, scoped
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client
from temporalio.exceptions import ApplicationError

from buddy.artifact_service import ArtifactService
from buddy.gateway.app import create_app
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import FinishRequest, TaskRequest
from buddy.workflows.relay import Relay, workflow_id
from common.runtime_fixture import PATCH_BYTES, PATCH_DIGEST
from executor.service import Executor
from fixture_launcher import DockerSandbox
from fixture_launcher.worker import build_fixture_worker
from integrations.fake_provider import FakeProvider
from integrations.object_store import FixtureBlobStore

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.chaos]


def rows(db, sql, *params):
    with connect(db.admin) as conn:
        return conn.execute(sql, params).fetchall()


def outcomes(db, goal):
    return rows(
        db,
        """
        SELECT l.task_id, a.object_ref, l.sha256, l.attempt_id, l.outcome_id
        FROM artifacts.links l
        JOIN artifacts.artifacts a ON (a.id,a.sha256)=(l.artifact_id,l.sha256)
        JOIN tasks.task_results r ON (r.id,r.attempt_id)=(l.outcome_id,l.attempt_id)
        WHERE l.goal_id=%s AND l.link_type='OUTCOME' AND a.state='ready'
          AND r.verified AND r.valid_until>statement_timestamp()
        ORDER BY l.task_id
    """,
        goal,
    )


def corrupt(content):
    return content[:-1] + bytes([content[-1] ^ 1])


@pytest.mark.e2e
@pytest.mark.gate("P07-T05")
@pytest.mark.gate("P07-T08")
def test_p06_both_proofs_committed_but_corrupt_reviewer_patch_prevents_completion(
    artifact_database, temporal_address, monkeypatch, record_property
):
    db = artifact_database
    goal = create_runtime_goal(db)
    store = FixtureBlobStore()
    observed = []

    async def scenario():
        client = await Client.connect(temporal_address, identity="local-readback-fixture")
        bridge = create_async_engine(db.relay.url(), hide_parameters=True)
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        relay = Relay(bridge, client, f"p06-fixture-{uuid4()}")
        service = ArtifactService(engine, store)
        read = service.read_verified

        async def tamper_at_finish(scope, chain, expected_sha256):
            # The reviewer consumes the builder's bytes first. Only finalization
            # reads the reviewer's own, separately committed artifact.
            if chain.task_id == "verify":
                proofs = outcomes(db, goal)
                key = proofs[1][1]
                observed.append((proofs, chain, expected_sha256, store.objects[key]))
                store.objects[key] = corrupt(PATCH_BYTES)
            return await read(scope, chain, expected_sha256)

        monkeypatch.setattr(service, "read_verified", tamper_at_finish)
        try:
            async with asyncio.timeout(75):
                assert await relay.deliver_one() == "DELIVERED"
                worker = await build_fixture_worker(
                    client,
                    engine,
                    await DockerSandbox.build(),
                    task_queue=relay.task_queue,
                    artifacts=service,
                    require_plan_claims=False,
                )
                handle = client.get_workflow_handle(workflow_id(goal))
                async with worker:
                    assert await handle.result(follow_runs=False) == "REQUIRES_REVIEW"
        finally:
            await engine.dispose()
            await bridge.dispose()

    asyncio.run(scenario())
    [(before, chain, digest, original)] = observed
    assert before == outcomes(db, goal)
    assert [p[0] for p in before] == ["patch", "verify"]
    assert before[1][2:] == (digest, chain.attempt_id, chain.outcome_id)
    assert digest == PATCH_DIGEST and original == PATCH_BYTES
    assert store.objects[before[0][1]] == PATCH_BYTES
    assert store.objects[before[1][1]] == corrupt(PATCH_BYTES)
    assert rows(db, "SELECT status FROM goals.goals WHERE id=%s", goal) == [("REQUIRES_REVIEW",)]
    assert not rows(db, "SELECT 1 FROM goals.fixture_publish_requirements WHERE goal_id=%s", goal)
    assert not rows(db, "SELECT 1 FROM policy.action_proposals WHERE goal_id=%s", goal)
    assert not rows(db, "SELECT 1 FROM executor.action_ledger")
    record_property("verified_results_before_corruption", len(before))
    record_property("corrupted_patch_final_status", "REQUIRES_REVIEW")


@pytest.mark.gate("P07-T05")
@pytest.mark.gate("P07-T08")
def test_p05_approval_waits_for_exact_provenance_read_even_with_stale_executor(
    artifact_database, monkeypatch, record_property
):
    db = artifact_database
    goal = create_workflow_goal(db)
    gid = str(goal)
    store = FixtureBlobStore()

    async def scenario():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        dispatch = create_async_engine(db.executor.url(), hide_parameters=True)
        service = ArtifactService(engine, store)
        acts = GoalActivities(engine, fixture=FixtureBehavior(fake_publish=True), artifacts=service)
        provider = AsyncMock(wraps=FakeProvider(db.provider.url()))
        executor = Executor(dispatch, provider)
        try:
            await acts.load_plan(gid)
            for task in ("inspect", "verify"):
                assert (await acts.run_task(TaskRequest(gid, 1, task))).verified
            plan = await acts.refresh_goal(gid)
            assert plan.action_state == "NEEDS_APPROVAL"
            action = plan.action_id
            proofs = outcomes(db, goal)
            assert [p[0] for p in proofs] == ["inspect", "verify"]
            _, key, digest, attempt, result = proofs[1]
            content = store.objects[key]
            assert sha256(content).hexdigest() == digest != PATCH_DIGEST
            with TestClient(create_app(db.settings, db.gateway, artifact_store=store)) as api:
                path = f"/api/v1/actions/{action}"
                opts = scoped(db)
                preview = api.get(path, **opts).json()
                assert preview["action"]["payload"]["artifact_sha256"] == digest
                opts["headers"]["Idempotency-Key"] = str(uuid4())
                assert (
                    api.post(path + "/approval", json=command(preview), **opts).status_code == 202
                )

            entered, release = asyncio.Event(), asyncio.Event()
            read = service.read_verified
            seen = []

            async def blocked(scope, chain, expected_sha256):
                if chain.task_id == "verify":
                    seen.append(
                        (chain.action_id, chain.attempt_id, chain.outcome_id, expected_sha256)
                    )
                    entered.set()
                    await release.wait()
                return await read(scope, chain, expected_sha256)

            async def no_dispatch():
                assert rows(db, "SELECT status FROM goals.goals WHERE id=%s", goal) == [
                    ("WAITING_OWNER",)
                ]
                assert await executor.execute(action) == "DENIED"
                provider.execute.assert_not_awaited()
                assert not rows(db, "SELECT 1 FROM executor.action_ledger")
                assert not rows(db, "SELECT 1 FROM fake_provider.effects")

            with (
                monkeypatch.context() as patch,
                pytest.raises(ApplicationError, match="ARTIFACT_UNVERIFIED"),
            ):
                patch.setattr(service, "read_verified", blocked)
                async with asyncio.timeout(12):
                    pending = asyncio.create_task(acts.refresh_goal(gid))
                    try:
                        await entered.wait()
                        await no_dispatch()
                        store.objects[key] = corrupt(content)
                    finally:
                        release.set()
                        await pending
            assert seen == [(UUID(action), attempt, result, digest)]
            await no_dispatch()
            assert outcomes(db, goal) == proofs

            # Recover the exact same synthetic bytes, not a substitute approval.
            store.objects[key] = content
            resumed = await acts.refresh_goal(gid)
            assert (resumed.action_id, resumed.action_state) == (action, "APPROVED")
            assert rows(db, "SELECT status FROM goals.goals WHERE id=%s", goal) == [("RUNNING",)]
            assert await executor.execute(action) == "SUCCEEDED"
            provider.execute.assert_awaited_once()
            store.objects[key] = corrupt(content)
            assert await acts.finish_goal(FinishRequest(gid, 1, "VERIFY")) == "REQUIRES_REVIEW"
            assert rows(db, "SELECT state FROM executor.action_ledger") == [("SUCCEEDED",)]
            assert outcomes(db, goal) == proofs
        finally:
            await engine.dispose()
            await dispatch.dispose()

    asyncio.run(scenario())
    record_property("blocked_or_failed_read_dispatches", 0)
    record_property("repaired_approval_fake_dispatches", 1)
    record_property("corrupted_provenance_final_status", "REQUIRES_REVIEW")
