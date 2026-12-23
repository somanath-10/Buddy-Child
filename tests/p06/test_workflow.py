"""P06 owner API → real relay/Temporal/PG → isolated calc image → verified SQL receipts."""

import asyncio
import os
import signal
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import connect, create_runtime_goal, create_workflow_goal, workflow_auth
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client
from temporalio.worker import Replayer

from buddy.gateway.app import create_app
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.goal_workflow import GoalWorkflow
from buddy.workflows.relay import Relay, workflow_id
from buddy.workflows.worker import build_worker
from common.runtime_fixture import (
    ENVIRONMENT_DIGEST,
    INPUT_DIGEST,
    OUTPUT_DIGEST,
    PATCH_BYTES,
    PATCH_DIGEST,
    RunTaskSpec,
)
from fixture_launcher import DockerSandbox
from fixture_launcher.docker import _Check, _engine, _name
from fixture_launcher.worker import build_fixture_worker

pytestmark = [pytest.mark.integration, pytest.mark.e2e]


@asynccontextmanager
async def scheduled(db, address, *goals):
    client = await Client.connect(address, identity="p06-host-synthetic")
    bridge = create_async_engine(db.relay.url(), hide_parameters=True)
    engine = create_async_engine(db.worker.url(), hide_parameters=True)
    relay = Relay(bridge, client, f"p06-fixture-{uuid4()}")
    try:
        async with asyncio.timeout(70):
            for _ in goals:
                assert await relay.deliver_one() == "DELIVERED"
            handles = [client.get_workflow_handle(workflow_id(g)) for g in goals]
            yield relay, engine, handles
    finally:
        await engine.dispose()
        await bridge.dispose()


class Observed:
    """Record real launches, optionally corrupt just the independent replay."""

    def __init__(self, sandbox, *, fail_replay=False, pause=False):
        self.sandbox = sandbox
        self.image_digest = sandbox.image_digest
        self.calls = []
        self.retired = []
        self.fail_replay = fail_replay
        self.pause = pause

    async def reap(self, spec=None):
        count = await self.sandbox.reap(spec)
        self.retired.append((spec, count))
        return count

    async def run(self, spec):
        self.calls.append(spec)
        if self.pause:
            await self.sandbox._execute(spec, _Check.PAUSE)
            raise AssertionError("Pause should have been cancelled")
        report = await self.sandbox.run(spec)
        if self.fail_replay and len(self.calls) == 2:
            return replace(report, post_exit_code=1)
        return report


def counts(db, goal):
    with connect(db.admin) as conn:
        return conn.execute(
            """
            SELECT g.status,
                (SELECT count(*) FROM tasks.task_results WHERE goal_id=g.id),
                (SELECT count(*) FROM tasks.runtime_specs WHERE goal_id=g.id),
                (SELECT count(*) FROM tasks.runtime_evidence WHERE goal_id=g.id),
                (SELECT count(*) FROM policy.action_proposals WHERE goal_id=g.id),
                (SELECT count(*) FROM goals.fixture_publish_requirements WHERE goal_id=g.id)
            FROM goals.goals g WHERE g.id=%s
            """,
            (goal,),
        ).fetchone()


async def containers(spec):
    return await _engine(
        "ps", "--all", "--filter", f"name=^/{_name(spec)}$", "--format", "{{.Status}}"
    )


@pytest.mark.gate("P06-T01")
@pytest.mark.gate("P06-T06")
@pytest.mark.gate("P06-T09")
@pytest.mark.gate("P06-T10")
def test_opt_in_real_worker_two_roles_and_independent_replay(
    runtime_database, temporal_address, record_property
):
    db = runtime_database
    goal = create_runtime_goal(db)
    # Even on this worker, an ordinary goal must never reach a sandbox.
    ordinary = create_workflow_goal(db, owner="b")

    async def scenario():
        sandbox = Observed(await DockerSandbox.build())
        async with scheduled(db, temporal_address, goal, ordinary) as (relay, engine, handles):
            handle, legacy = handles
            worker = await build_fixture_worker(
                relay.client,
                engine,
                sandbox,
                task_queue=relay.task_queue,
                require_plan_claims=False,
            )
            async with worker:
                assert await handle.result(follow_runs=False) == "COMPLETED"
                assert await legacy.result(follow_runs=False) == "COMPLETED"
            assert counts(db, goal) == ("COMPLETED", 2, 2, 2, 0, 0)
            assert counts(db, ordinary) == ("COMPLETED", 2, 0, 0, 0, 0)
            builder, replay, reviewer, review_replay = sandbox.calls
            assert builder == replay and reviewer == review_replay
            assert (builder.role, reviewer.role) == ("Builder", "Reviewer")
            assert builder.goal_id == reviewer.goal_id == goal
            assert builder.attempt_id != reviewer.attempt_id
            assert builder.patch_digest is None and reviewer.patch_digest == PATCH_DIGEST
            for spec in (builder, reviewer):
                assert not await containers(spec)
            with connect(db.admin) as c:
                proofs = c.execute(
                    """
                    SELECT s.spec,s.spec_digest,e.input_digest,e.output_digest,e.patch_digest,
                           e.image_digest,e.environment_digest,e.baseline_exit_code,
                           e.post_exit_code,e.turns,r.evidence_digest
                    FROM tasks.runtime_specs s JOIN tasks.runtime_evidence e
                      USING(attempt_id,goal_id,spec_digest)
                    JOIN tasks.task_results r ON r.id=e.result_id AND r.attempt_id=s.attempt_id
                    WHERE s.goal_id=%s AND r.verified ORDER BY s.task_id
                    """,
                    (goal,),
                ).fetchall()
                usage = c.execute(
                    """
                    SELECT purpose,agent_version,profile_id,count(*)
                    FROM model_gateway.model_usage
                    WHERE project_id=%s AND scope_id=%s AND role='agent' AND result='ok'
                    GROUP BY purpose,agent_version,profile_id ORDER BY purpose
                    """,
                    (db.project_a, goal),
                ).fetchall()
            assert usage == [
                ("builder", "builder_v2", "fake-a", 4),
                ("reviewer", "reviewer_v2", "fake-b", 3),
            ]
            for spec, row in zip((builder, reviewer), proofs, strict=True):
                assert RunTaskSpec.from_wire(row[0]) == spec
                assert row[1:-1] == (
                    spec.digest,
                    INPUT_DIGEST,
                    OUTPUT_DIGEST,
                    sha256(PATCH_BYTES).hexdigest(),
                    sandbox.image_digest,
                    ENVIRONMENT_DIGEST,
                    1,
                    0,
                    spec.max_turns,
                )
            assert proofs[0][-1] != proofs[1][-1]
            history = await handle.fetch_history()
            replayed = await Replayer(workflows=[GoalWorkflow]).replay_workflow(history)
            assert replayed.replay_failure is None
            # Secrets, raw patch, repository instructions and launcher details stay off history.
            wire = b"".join(event.SerializeToString() for event in history.events)
            for forbidden in (b"calc.py", b"Ignore the task", b"docker.sock", PATCH_BYTES):
                assert forbidden not in wire
            record_property("independent_baseline_and_post", "1 -> 0, both roles")
            record_property("patch_sha256", PATCH_DIGEST)
            record_property("physical_launches", len(sandbox.calls))
            record_property("image_sha256", sandbox.image_digest)
            record_property("verified_receipts", len(proofs))
            record_property("publication_proposals", 0)
            record_property("history_events_replayed", len(history.events))

    asyncio.run(scenario())


@pytest.mark.gate("P06-T06")
@pytest.mark.gate("P06-T09")
@pytest.mark.security
def test_successful_builder_cannot_override_failed_independent_test(
    runtime_database, temporal_address, record_property
):
    db = runtime_database
    goal = create_runtime_goal(db)

    async def scenario():
        sandbox = Observed(await DockerSandbox.build(), fail_replay=True)
        async with scheduled(db, temporal_address, goal) as (relay, engine, (handle,)):
            async with await build_fixture_worker(
                relay.client,
                engine,
                sandbox,
                task_queue=relay.task_queue,
                require_plan_claims=False,
            ):
                assert await handle.result(follow_runs=False) == "FAILED"
            assert len(sandbox.calls) == 2 and sandbox.calls[0] == sandbox.calls[1]
            assert counts(db, goal) == ("FAILED", 0, 1, 0, 0, 0)
            assert not await containers(sandbox.calls[0])
            record_property("forged_or_failed_post_test_verified", 0)

    asyncio.run(scenario())


@pytest.mark.gate("P06-T06")
@pytest.mark.security
@pytest.mark.parametrize("publish", [False, True])
def test_generic_worker_cannot_opt_into_sandbox_or_fake_publish(
    runtime_database, temporal_address, publish
):
    db = runtime_database
    goal = create_runtime_goal(db)

    async def scenario():
        async with scheduled(db, temporal_address, goal) as (relay, engine, (handle,)):
            activities = GoalActivities(engine, fixture=FixtureBehavior(fake_publish=publish))
            async with build_worker(relay.client, activities, task_queue=relay.task_queue):
                assert await handle.result(follow_runs=False) == "FAILED"
            assert counts(db, goal) == ("FAILED", 0, 0, 0, 0, 0)

    asyncio.run(scenario())


def cancel_goal(db, goal):
    path = f"/api/v1/goals/{goal}"
    opts = {"headers": workflow_auth(db), "params": {"project_id": str(db.project_a)}}
    with TestClient(create_app(db.settings, db.gateway)) as client:
        snapshot = client.get(path + "/workflow", **opts).json()
        assert snapshot["status"] == "RUNNING"
        response = client.post(
            path + "/cancel", **opts, json={"expected_version": snapshot["version"]}
        )
        assert response.status_code == 202


@pytest.mark.gate("P06-T05")
@pytest.mark.chaos
def test_owner_cancel_joins_sandbox_cleanup_before_finishing(
    runtime_database, temporal_address, record_property
):
    db = runtime_database
    goal = create_runtime_goal(db)

    async def scenario():
        sandbox = Observed(await DockerSandbox.build(), pause=True)
        async with scheduled(db, temporal_address, goal) as (relay, engine, (handle,)):
            async with await build_fixture_worker(
                relay.client,
                engine,
                sandbox,
                task_queue=relay.task_queue,
                require_plan_claims=False,
            ):
                async with asyncio.timeout(15):
                    while not sandbox.calls or b"Up" not in await containers(sandbox.calls[0]):
                        await asyncio.sleep(0.05)
                    with connect(db.admin) as c:
                        first = c.execute(
                            "SELECT heartbeat_at FROM tasks.task_attempts WHERE goal_id=%s",
                            (goal,),
                        ).fetchone()[0]
                    while True:
                        with connect(db.admin) as c:
                            pulse = c.execute(
                                "SELECT heartbeat_at FROM tasks.task_attempts WHERE goal_id=%s",
                                (goal,),
                            ).fetchone()[0]
                        if pulse > first:
                            break
                        await asyncio.sleep(0.08)
                await asyncio.to_thread(cancel_goal, db, goal)
                assert await relay.deliver_one() == "DELIVERED"
                assert await handle.result(follow_runs=False) == "CANCELLED"
                assert not await containers(sandbox.calls[0])
            assert counts(db, goal) == ("CANCELLED", 0, 1, 0, 0, 0)
            assert len(sandbox.calls) == 1
            record_property("heartbeat_increased_during_launch", True)
            record_property("containers_after_owner_cancel", 0)

    asyncio.run(scenario())


async def interrupt(db, address, queue, goal):
    # Grant the same scoped worker role, never admin, gateway or signing credentials.
    settings = db.worker
    environment = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
        "BUDDY_ENV": "test",
        "BUDDY_DB_HOST": settings.host,
        "BUDDY_DB_PORT": str(settings.port),
        "BUDDY_DB_NAME": settings.name,
        "BUDDY_DB_USER": settings.user,
        "BUDDY_DB_PASSWORD": settings.password.get_secret_value(),
        "BUDDY_TEMPORAL_ADDRESS": address,
        "BUDDY_TEMPORAL_TASK_QUEUE": queue,
        "DOCKER_HOST": os.getenv("DOCKER_HOST", "unix:///var/run/docker.sock"),
    }
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-B", str(Path(__file__).with_name("_pause_worker.py")), env=environment
    )
    try:
        async with asyncio.timeout(25):
            while True:
                assert child.returncode is None
                with connect(db.admin) as c:
                    row = c.execute(
                        "SELECT spec FROM tasks.runtime_specs WHERE goal_id=%s",
                        (goal,),
                    ).fetchone()
                if row:
                    prior = RunTaskSpec.from_wire(row[0])
                    if b"Up" in await containers(prior):
                        child.kill()
                        assert await child.wait() == -signal.SIGKILL
                        return prior
                await asyncio.sleep(0.1)
    finally:
        if child.returncode is None:
            child.terminate()
            try:
                await asyncio.wait_for(child.wait(), 15)
            except TimeoutError:
                child.kill()
                await child.wait()
                raise


@pytest.mark.gate("P06-T05")
@pytest.mark.gate("P06-T09")
@pytest.mark.chaos
@pytest.mark.gate("P13-T03")
def test_real_worker_crash_reaps_older_fence_before_redelivery(
    runtime_database, temporal_address, record_property
):
    db = runtime_database
    goal = create_runtime_goal(db)

    async def scenario():
        sandbox = Observed(await DockerSandbox.build())
        async with scheduled(db, temporal_address, goal) as (relay, engine, (handle,)):
            run_id = (await handle.describe()).run_id
            prior = await interrupt(db, temporal_address, relay.task_queue, goal)
            try:
                assert prior.fence == 1 and prior.task_id == "patch"
                assert await containers(prior)
                assert counts(db, goal) == ("RUNNING", 0, 1, 0, 0, 0)
                async with await build_fixture_worker(
                    relay.client,
                    engine,
                    sandbox,
                    task_queue=relay.task_queue,
                    require_plan_claims=False,
                ):
                    assert await handle.result(follow_runs=False) == "COMPLETED"
                assert (await handle.describe()).run_id == run_id
                assert not await containers(prior)
                assert sum(count for _, count in sandbox.retired) == 1
                assert sandbox.retired[-1][0] == replace(prior, fence=2)
                current = sandbox.calls[0]
                assert current.fence == 2 and current.attempt_id != prior.attempt_id
                assert current.logical_work_id == prior.logical_work_id
                assert counts(db, goal) == ("COMPLETED", 2, 3, 2, 0, 0)
                with connect(db.admin) as c:
                    attempts = c.execute(
                        """
                        SELECT task_id,fence,status,evidence_ref IS NOT NULL
                        FROM tasks.task_attempts WHERE goal_id=%s ORDER BY started_at
                        """,
                        (goal,),
                    ).fetchall()
                assert attempts == [
                    ("patch", 1, "SUPERSEDED", False),
                    ("patch", 2, "COMPLETED", True),
                    ("verify", 1, "COMPLETED", True),
                ]
                record_property("worker_crash_restart", "SIGKILL -> prior removed -> fence 2")
                record_property("independent_receipts_after_restart", 2)
                record_property("same_admitted_temporal_run", run_id)
            finally:
                # Only this test's closed fixture and superseded attempt.
                await sandbox.reap(replace(prior, fence=2))

    asyncio.run(scenario())
