"""Exercise the real worker role over an isolated synthetic goal, never a live repository."""

import asyncio
from contextlib import asynccontextmanager

import pytest
from conftest import connect
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.exceptions import ApplicationError

from buddy.goals.workflow import locked_goal
from buddy.verification.fixture import fake_output
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import FinishRequest, TaskRequest, TaskResult

pytestmark = [pytest.mark.integration, pytest.mark.security]


@asynccontextmanager
async def worker(database, **flags):
    engine = create_async_engine(database.worker.url(), hide_parameters=True)
    try:
        yield GoalActivities(engine, fixture=FixtureBehavior(**flags))
    finally:
        await engine.dispose()


@pytest.mark.gate("P04-T01")
def test_dag_dedup_and_proof_bound_completion(workflow_database, workflow_goal):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(workflow_database) as actions:
            plan = await actions.load_plan(goal)
            assert await actions.load_plan(goal) == plan
            assert [(t.task_id, t.depends_on) for t in plan.tasks] == [
                ("inspect", []),
                ("verify", ["inspect"]),
            ]
            with pytest.raises(ApplicationError, match="DEPENDENCY_NOT_VERIFIED"):
                await actions.run_task(TaskRequest(goal, 1, "verify"))
            for name in ("inspect", "verify"):
                request = TaskRequest(goal, 1, name)
                result = await actions.run_task(request)
                assert result == TaskResult(name, "COMPLETED", True)
                assert await actions.run_task(request) == result
            assert all(t.verified for t in (await actions.refresh_goal(goal)).tasks)
            final = FinishRequest(goal, 1, "VERIFY")
            assert await actions.finish_goal(final) == "COMPLETED"
            assert await actions.finish_goal(final) == "COMPLETED"
            assert await actions.run_task(TaskRequest(goal, 1, "verify")) == TaskResult(
                "verify", "COMPLETED", True
            )

    asyncio.run(scenario())
    with connect(workflow_database.admin) as db:
        assert db.execute(
            """
            SELECT a.task_id,a.status,r.verified,a.evidence_ref=r.id,a.ended_at>=a.started_at,
                   a.heartbeat_at>=a.started_at
            FROM tasks.task_attempts a JOIN tasks.task_results r ON r.attempt_id=a.id
            WHERE a.goal_id=%s ORDER BY a.started_at
        """,
            (workflow_goal,),
        ).fetchall() == [
            (name, "COMPLETED", True, True, True, True) for name in ("inspect", "verify")
        ]


@pytest.mark.gate("P04-T03")
@pytest.mark.gate("P04-T05")
def test_failed_evidence_and_bounded_transient(workflow_database, workflow_goal):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(
            workflow_database, transient_task="inspect", fail_task="inspect"
        ) as actions:
            await actions.load_plan(goal)
            request = TaskRequest(goal, 1, "inspect")
            with pytest.raises(ApplicationError) as retry:
                await actions.run_task(request)
            assert retry.value.type == "TRANSIENT" and not retry.value.non_retryable
            with pytest.raises(ApplicationError) as error:
                await actions.run_task(request)
            assert error.value.type == "INVALID" and error.value.non_retryable
            assert await actions.run_task(request) == TaskResult("inspect", "FAILED")
            with pytest.raises(ApplicationError, match="DEPENDENCY_NOT_VERIFIED"):
                await actions.run_task(TaskRequest(goal, 1, "verify"))
            assert await actions.finish_goal(FinishRequest(goal, 1, "VERIFY")) == "FAILED"

    asyncio.run(scenario())
    with connect(workflow_database.admin) as db:
        assert db.execute("""
            SELECT task_id,attempt_no,fence,status,error_code FROM tasks.task_attempts
            ORDER BY attempt_no
        """).fetchall() == [
            ("inspect", 1, 1, "RETRY_WAIT", "TRANSIENT_CONNECTION"),
            ("inspect", 2, 2, "FAILED", "INVALID_EVIDENCE"),
        ]
        assert not db.execute("SELECT 1 FROM tasks.task_results").fetchall()


@pytest.mark.gate("P04-T05")
def test_redelivery_fences_late_result_and_rejects_stale_version(workflow_database, workflow_goal):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(workflow_database) as actions:
            await actions.load_plan(goal)
            async with locked_goal(actions.engine, goal) as state:
                work = await state.execution(1)
                first = await work.claim(work.work["inspect"], delivery=1)
            async with locked_goal(actions.engine, goal) as state:
                work = await state.execution(1)
                second = await work.claim(work.work["inspect"], delivery=2)
            assert second.fence == first.fence + 1
            with pytest.raises(ApplicationError, match="STALE_ATTEMPT"):
                async with locked_goal(actions.engine, goal) as state:
                    work = await state.execution(1)
                    await work.resolve(work.work["inspect"], first, fake_output())
            async with locked_goal(actions.engine, goal) as state:
                work = await state.execution(1)
                await work.resolve(work.work["inspect"], second, fake_output())
            assert (await actions.refresh_goal(goal)).tasks[0].verified

    asyncio.run(scenario())
    with connect(workflow_database.admin) as db:
        assert db.execute("""
            SELECT status, evidence_ref IS NOT NULL FROM tasks.task_attempts ORDER BY attempt_no
        """).fetchall() == [("SUPERSEDED", False), ("COMPLETED", True)]


@pytest.mark.gate("P04-T09")
def test_replan_fences_verified_reuse_expires_without_extending_lifetime(
    workflow_database, workflow_goal
):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(workflow_database) as actions:
            await actions.load_plan(goal)
            await actions.run_task(TaskRequest(goal, 1, "inspect"))
            async with locked_goal(actions.engine, goal) as state:
                work = await state.execution(1)
                await work.claim(work.work["verify"])
            second = await actions.replan(goal, 1)
            assert second.revision == 2 and [t.verified for t in second.tasks] == [True, False]
            with pytest.raises(ApplicationError, match="STALE_REVISION"):
                await actions.run_task(TaskRequest(goal, 1, "verify"))
            with pytest.raises(ApplicationError, match="STALE_REVISION"):
                await actions.finish_goal(FinishRequest(goal, 1, "VERIFY"))
            with connect(workflow_database.admin) as db:
                assert db.execute("""
                    SELECT new.reused_from=prior.id,new.evidence_digest=prior.evidence_digest,
                           new.valid_until=prior.valid_until,new.logical_work_id<>prior.logical_work_id
                    FROM tasks.task_results new JOIN tasks.task_results prior ON prior.revision=1
                    WHERE new.revision=2
                """).fetchall() == [(True, True, True, True)]
                assert db.execute("""
                    SELECT status FROM tasks.task_attempts WHERE task_id='verify' AND revision=1
                """).fetchone() == ("SUPERSEDED",)
                db.execute(
                    "UPDATE tasks.task_results SET valid_until=clock_timestamp()-interval '1 second' WHERE revision=2"
                )
            third = await actions.replan(goal, 2)
            assert third.revision == 3 and not any(t.verified for t in third.tasks)
            with pytest.raises(ApplicationError, match="STALE_REVISION"):
                await actions.replan(goal, 3)
            assert await actions.finish_goal(FinishRequest(goal, 3, "VERIFY")) == "FAILED"

    asyncio.run(scenario())
    with connect(workflow_database.admin) as db:
        assert db.execute(
            "SELECT revision,status FROM plans.plan_revisions ORDER BY revision"
        ).fetchall() == [(1, "SUPERSEDED"), (2, "SUPERSEDED"), (3, "ACTIVE")]


@pytest.mark.gate("P04-T09")
def test_mismatched_evidence_not_reused_or_trusted(workflow_database, workflow_goal):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(workflow_database) as actions:
            await actions.load_plan(goal)
            for key in ("inspect", "verify"):
                await actions.run_task(TaskRequest(goal, 1, key))
            with connect(workflow_database.admin) as db:
                db.execute(
                    "UPDATE tasks.task_results SET evidence_digest=repeat('0',64) WHERE task_id='inspect'"
                )
            assert not any(t.verified for t in (await actions.refresh_goal(goal)).tasks)
            assert not any(t.verified for t in (await actions.replan(goal, 1)).tasks)
            assert await actions.finish_goal(FinishRequest(goal, 2, "VERIFY")) == "FAILED"

    asyncio.run(scenario())


@pytest.mark.gate("P04-T12")
@pytest.mark.parametrize(
    ("failure", "reason", "expected"),
    [
        ("optional", "VERIFY", "COMPLETED"),
        ("verify", "VERIFY", "PARTIAL"),
        (None, "CANCEL_REQUESTED", "PARTIAL"),
        (None, "CANCEL_REQUESTED", "CANCELLED"),
    ],
)
def test_optional_required_and_cancel_preserve_truth(
    workflow_database, workflow_goal, failure, reason, expected
):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(workflow_database, optional_task=True, fail_task=failure) as actions:
            await actions.load_plan(goal)
            if expected != "CANCELLED":
                await actions.run_task(TaskRequest(goal, 1, "inspect"))
            if failure:
                for key in ("verify", "optional"):
                    if key == failure:
                        with pytest.raises(ApplicationError, match="INVALID_EVIDENCE"):
                            await actions.run_task(TaskRequest(goal, 1, key))
                    else:
                        await actions.run_task(TaskRequest(goal, 1, key))
            assert await actions.finish_goal(FinishRequest(goal, 1, reason)) == expected

    asyncio.run(scenario())


@pytest.mark.gate("P04-T12")
def test_uncertain_is_never_cancelled(workflow_database, workflow_goal):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(workflow_database) as actions:
            await actions.load_plan(goal)
            with connect(workflow_database.admin) as db:
                db.execute("UPDATE tasks.tasks SET status='UNCERTAIN' WHERE task_id='inspect'")
            assert (
                await actions.finish_goal(FinishRequest(goal, 1, "CANCEL_REQUESTED"))
                == "REQUIRES_REVIEW"
            )

    asyncio.run(scenario())


@pytest.mark.gate("P04-T09")
def test_replan_replaces_open_question_and_cannot_silently_resume(workflow_database, workflow_goal):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(workflow_database, ask_owner=True) as actions:
            original = await actions.load_plan(goal)
            assert original.decision == "OPEN"
        async with worker(workflow_database) as restarted:
            replacement = await restarted.replan(goal, 1)
            assert replacement.revision == 2 and replacement.decision == "OPEN"
            assert replacement.question_id != original.question_id
            with pytest.raises(ApplicationError, match="GOAL_NOT_RUNNING"):
                await restarted.run_task(TaskRequest(goal, 2, "inspect"))

    asyncio.run(scenario())
    with connect(workflow_database.admin) as db:
        assert db.execute(
            "SELECT plan_revision,state FROM owner_decisions.questions ORDER BY plan_revision"
        ).fetchall() == [(1, "CANCELLED"), (2, "OPEN")]
        assert not db.execute("SELECT 1 FROM tasks.task_attempts").fetchall()


@pytest.mark.gate("P04-T09")
def test_reuse_matches_all_inputs_not_just_task_names(workflow_database, workflow_goal):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(workflow_database) as actions:
            await actions.load_plan(goal)
            for key in ("inspect", "verify"):
                await actions.run_task(TaskRequest(goal, 1, key))
        async with worker(workflow_database, wide_plan=True) as restarted:
            wide = await restarted.replan(goal, 1)
            assert [t.task_id for t in wide.tasks if t.verified] == ["inspect"]
            assert len(wide.tasks) == 7 and len(wide.tasks[-1].depends_on) == 6
            with pytest.raises(ApplicationError, match="DEPENDENCY_NOT_VERIFIED"):
                await restarted.run_task(TaskRequest(goal, 2, "verify"))

    asyncio.run(scenario())


@pytest.mark.gate("P04-T05")
def test_late_delivery_cannot_replace_newer_claim(workflow_database, workflow_goal):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(workflow_database) as actions:
            await actions.load_plan(goal)
            async with locked_goal(actions.engine, goal) as state:
                work = await state.execution(1)
                claim = await work.claim(work.work["inspect"], delivery=2)
                assert claim.fence == 2
            with pytest.raises(ApplicationError, match="STALE_DELIVERY"):
                async with locked_goal(actions.engine, goal) as state:
                    work = await state.execution(1)
                    await work.claim(work.work["inspect"], delivery=1)
            async with locked_goal(actions.engine, goal) as state:
                work = await state.execution(1)
                await work.resolve(work.work["inspect"], claim, fake_output())

    asyncio.run(scenario())


@pytest.mark.gate("P04-T05")
@pytest.mark.parametrize("revoked", [True, False])
def test_revocation_or_invalid_pins_halt_without_publishing_results(
    workflow_database, workflow_goal, revoked
):
    goal = str(workflow_goal)

    async def scenario():
        async with worker(workflow_database) as actions:
            await actions.load_plan(goal)
            async with locked_goal(actions.engine, goal) as state:
                work = await state.execution(1)
                await work.claim(work.work["inspect"])
            with connect(workflow_database.admin) as db:
                if revoked:
                    db.execute(
                        "UPDATE identity.memberships SET active=false WHERE project_id=%s",
                        (workflow_database.project_a,),
                    )
                else:
                    db.execute(
                        "UPDATE tasks.strategy_selections SET verification_rule_version=verification_rule_version+1"
                    )
            with pytest.raises(ApplicationError) as err:
                await actions.refresh_goal(goal)
            assert err.value.type == ("DENIED" if revoked else "INVALID")
            assert (
                await actions.finish_goal(FinishRequest(goal, 1, "REQUIRES_REVIEW"))
                == "REQUIRES_REVIEW"
            )

    asyncio.run(scenario())
    with connect(workflow_database.admin) as db:
        assert db.execute(
            "SELECT status,error_code,ended_at IS NOT NULL FROM tasks.task_attempts"
        ).fetchall() == [("CANCELLED", "RECONCILIATION_REQUIRED", True)]
        assert db.execute("SELECT DISTINCT status FROM tasks.tasks").fetchall() == [
            ("REQUIRES_REVIEW",)
        ]
        assert not db.execute("SELECT 1 FROM tasks.task_results").fetchall()
