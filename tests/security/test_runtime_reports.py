"""PostgreSQL result-port tests; the independent launcher is a controlled test double.

P06 launch/isolation tests exercise actual containers. These tests isolate Tasks'
physical grants, transaction boundaries, evidence provenance and stale claims.
"""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from conftest import connect, create_runtime_goal
from psycopg.types.json import Jsonb
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.exceptions import ApplicationError

from buddy.goals.workflow import locked_goal
from buddy.plans.validation import PlanRejected
from buddy.tasks.execution import heartbeat
from buddy.verification.fixture import fake_output
from buddy.verification.runtime import verify_independently
from buddy.workflows.activities import GoalActivities
from buddy.workflows.runtime import RuntimeDispatch
from common.runtime_fixture import (
    OUTPUT_DIGEST,
    PATCH_BYTES,
    PATCH_DIGEST,
    RunResult,
    SandboxReport,
)

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P06-T09")]


def report(spec):
    return SandboxReport(
        input_digest=spec.input_digest,
        output_digest=OUTPUT_DIGEST,
        patch_digest=PATCH_DIGEST,
        image_digest=spec.image_digest,
        environment_digest=spec.environment_digest,
        spec_digest=spec.digest,
        baseline_exit_code=1,
        post_exit_code=0,
        patch=PATCH_BYTES,
    )


class ReplayDouble:
    image_digest = "7" * 64

    async def run(self, spec):
        return report(spec)


async def independent(spec):
    return await verify_independently(
        spec, RunResult(spec, report(spec), spec.max_turns), ReplayDouble()
    )


@asynccontextmanager
async def active(db):
    goal = str(create_runtime_goal(db))
    engine = create_async_engine(db.worker.url(), hide_parameters=True)
    try:
        actions = GoalActivities(engine, runtime=RuntimeDispatch(None, ReplayDouble()))
        snapshot = await actions.load_plan(goal)
        assert [task.task_id for task in snapshot.tasks] == ["patch", "verify"]
        yield engine, goal
    finally:
        await engine.dispose()


async def claim(engine, goal, task="patch", delivery=1):
    async with locked_goal(engine, goal) as state:
        work = await state.execution(1)
        return await work.claim_runtime(
            work.work[task], delivery=delivery, image_digest=ReplayDouble.image_digest
        )


@pytest.mark.gate("P06-T05")
def test_current_lease_only_and_independent_proof_reload(runtime_database, record_property):
    d = runtime_database

    async def scenario():
        async with active(d) as (engine, goal):
            with pytest.raises(ApplicationError, match="DEPENDENCY_NOT_VERIFIED"):
                await claim(engine, goal, "verify")
            first, stale = await claim(engine, goal)
            old_receipt = await independent(stale)
            attempt, spec = await claim(engine, goal, delivery=2)
            assert spec.logical_work_id == stale.logical_work_id
            assert spec.selection_id == stale.selection_id and spec.digest != stale.digest
            async with locked_goal(engine, goal) as state:
                work = await state.execution(1)
                item = work.work["patch"]
                assert await work.running_spec(item) == spec
                await heartbeat(state.conn, attempt, spec=spec)
                for bad, candidate in (
                    (first, stale),
                    (attempt, stale),
                    (attempt, None),
                    (replace(attempt, version=attempt.version + 1), spec),
                    (replace(attempt, id=uuid4()), spec),
                ):
                    with pytest.raises(PlanRejected, match="STALE_ATTEMPT"):
                        await heartbeat(state.conn, bad, spec=candidate)
                for bad in (
                    first,
                    replace(attempt, id=uuid4()),
                    replace(attempt, fence=attempt.fence - 1),
                    replace(attempt, version=attempt.version + 1),
                ):
                    with pytest.raises(PlanRejected, match="STALE_ATTEMPT"):
                        await work.resolve(item, bad, old_receipt)
                assert not await state.conn.scalar(text("SELECT 1 FROM tasks.task_results"))
                await work.resolve(item, attempt, await independent(spec))
                assert item.proof
            async with locked_goal(engine, goal) as state:
                work = await state.execution(1)
                with pytest.raises(PlanRejected, match="DEPENDENCY_NOT_VERIFIED"):
                    await work.claim_runtime(work.work["verify"], delivery=1, image_digest="9" * 64)
            reviewer, review_spec = await claim(engine, goal, "verify")
            assert review_spec.patch_digest == PATCH_DIGEST
            async with locked_goal(engine, goal) as state:
                work = await state.execution(1)
                await work.resolve(work.work["verify"], reviewer, await independent(review_spec))
            async with locked_goal(engine, goal) as state:
                work = await state.execution(1)
                assert all(item.proof for item in work.work.values())
            with connect(d.admin) as db:
                assert db.execute("""
                    SELECT t.task_id,e.turns,e.baseline_exit_code,e.post_exit_code,e.patch_digest,
                           e.spec_digest=s.spec_digest,e.attempt_id=t.id
                    FROM tasks.runtime_evidence e JOIN tasks.runtime_specs s USING(attempt_id)
                    JOIN tasks.task_attempts t ON t.id=s.attempt_id ORDER BY t.task_id
                """).fetchall() == [
                    ("patch", 4, 1, 0, PATCH_DIGEST, True, True),
                    ("verify", 3, 1, 0, PATCH_DIGEST, True, True),
                ]
                assert db.execute(
                    "SELECT status,evidence_ref FROM tasks.task_attempts WHERE id=%s", (first.id,)
                ).fetchone() == ("SUPERSEDED", None)
                # An administrative corruption fixture: invalidate both parent and dependent.
                db.execute(
                    "UPDATE tasks.runtime_evidence SET output_digest=repeat('0',64) WHERE attempt_id=%s",
                    (attempt.id,),
                )
            async with locked_goal(engine, goal) as state:
                work = await state.execution(1)
                assert not any(item.proof for item in work.work.values())

    asyncio.run(scenario())
    record_property("stale_heartbeat_or_resolution_rejections", 9)
    record_property("corrupt_parent_invalidates_required_descendants", True)


def test_raw_report_and_mutated_pins_never_verify(runtime_database, record_property):
    async def scenario():
        async with active(runtime_database) as (engine, goal):
            attempt, spec = await claim(engine, goal)
            good = await independent(spec)
            invalid = [
                fake_output(),
                good.result,  # exact hashes and exits but no separate verifier
                replace(good, _seal=object()),
                replace(good, check=good.result.report),
                replace(good, check=replace(good.check, patch=b"wrong")),
                replace(good, check=replace(good.check, post_exit_code=1)),
                replace(good, check=replace(good.check, output_digest="a" * 64)),
            ]
            for changed in (
                {"project_id": uuid4()},
                {"goal_id": uuid4()},
                {"attempt_id": uuid4()},
                {"logical_work_id": uuid4()},
                {"selection_id": uuid4()},
                {"fence": 3},
                {"task_version": spec.task_version + 1},
                {"plan_revision": 2},
                {"strategy_id": "inspect_first"},
                {"strategy_version": 2},
                {"registry_manifest_id": "registry_fixture_v1"},
                {"image_digest": "f" * 64},
                {"input_digest": "f" * 64},
                {"environment_digest": "f" * 64},
                {"tool_manifest_digest": "f" * 64},
                {"allowed_tool_ids": ()},
                {"verification_rule_version": 1},
                {"max_turns": 42},
            ):
                invalid.append(
                    replace(good, result=replace(good.result, spec=replace(spec, **changed)))
                )
            # Even a structurally valid different dispatch with a fresh trusted
            # verifier receipt must not satisfy this claim.
            invalid.append(await independent(replace(spec, attempt_id=uuid4())))
            async with locked_goal(engine, goal) as state:
                for output in invalid:
                    tx = await state.conn.begin_nested()
                    try:
                        work = await state.execution(1)
                        item = work.work["patch"]
                        await work.resolve(item, attempt, output)
                        assert item.status == "FAILED" and not item.proof
                        assert not await state.conn.scalar(text("SELECT 1 FROM tasks.task_results"))
                        assert not await state.conn.scalar(
                            text("SELECT 1 FROM tasks.runtime_evidence")
                        )
                    finally:
                        await tx.rollback()
                work = await state.execution(1)
                await work.resolve(work.work["patch"], attempt, good.result)
            return len(invalid)

    record_property("forged_or_mismatched_reports_rejected", asyncio.run(scenario()))
    with connect(runtime_database.admin) as db:
        assert db.execute("SELECT status,error_code FROM tasks.task_attempts").fetchall() == [
            ("FAILED", "INVALID_EVIDENCE")
        ]
        assert db.execute("SELECT count(*) FROM tasks.task_results").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM tasks.runtime_evidence").fetchone() == (0,)


@pytest.mark.gate("P06-T05")
def test_expired_lease_readable_only_for_cleanup(runtime_database):
    async def scenario():
        async with active(runtime_database) as (engine, goal):
            attempt, spec = await claim(engine, goal)
            expired = replace(spec, deadline=datetime.now(UTC) - timedelta(seconds=1))
            with connect(runtime_database.admin) as db:
                # Advance the test lease into the past without sleeping or changing host time.
                db.execute(
                    """UPDATE tasks.runtime_specs SET deadline=%s,issued_at=%s,spec=%s,spec_digest=%s
                       WHERE attempt_id=%s""",
                    (
                        expired.deadline,
                        expired.deadline - timedelta(seconds=10),
                        Jsonb(expired.to_wire()),
                        expired.digest,
                        attempt.id,
                    ),
                )
            async with locked_goal(engine, goal) as state:
                work = await state.execution(1)
                item = work.work["patch"]
                assert await work.running_spec(item) == expired
                with pytest.raises(PlanRejected, match="STALE_ATTEMPT"):
                    await heartbeat(state.conn, attempt, spec=expired)
                await work.resolve(item, attempt, await independent(expired))
                assert item.status == "FAILED" and not item.proof
                assert not await state.conn.scalar(text("SELECT 1 FROM tasks.task_results"))

    asyncio.run(scenario())


def test_revoked_goal_cannot_consume_current_attempt(runtime_database):
    async def scenario():
        async with active(runtime_database) as (engine, goal):
            attempt, spec = await claim(engine, goal)
            receipt = await independent(spec)
            async with locked_goal(engine, goal) as state:
                work = await state.execution(1)
                await state.move("CANCEL_REQUESTED")
                with pytest.raises(PlanRejected, match="STALE_ATTEMPT"):
                    await heartbeat(state.conn, attempt, spec=spec)
                with pytest.raises(PlanRejected, match="STALE_REVISION"):
                    await work.resolve(work.work["patch"], attempt, receipt)
                with pytest.raises(PlanRejected, match="STALE_REVISION"):
                    await work.claim_runtime(
                        work.work["patch"], delivery=2, image_digest=spec.image_digest
                    )
                assert not await state.conn.scalar(text("SELECT 1 FROM tasks.task_results"))
                assert not await state.conn.scalar(text("SELECT 1 FROM tasks.runtime_evidence"))
                await work.stop()

    asyncio.run(scenario())
