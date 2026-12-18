"""Verification, learning outbox atomicity and strict upstream provenance."""

import asyncio
from dataclasses import replace
from uuid import UUID

import psycopg
import pytest
from conftest import connect, create_workflow_goal
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p08_support import publication
from p09_support import rows, verified_fixture_goal
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.exceptions import ApplicationError

from buddy.goals.workflow import locked_goal
from buddy.learning_boundary import outbox
from buddy.verification.outcomes import record_outcomes
from buddy.workflows.activities import GoalActivities
from buddy.workflows.contracts import FinishRequest, TaskRequest
from common.experience import digest

pytestmark = [pytest.mark.integration]


def balances(db):
    return rows(
        db,
        """
        SELECT high_watermark,
          (SELECT count(*) FROM learning.experience_outbox),
          (SELECT count(*) FROM verification.verified_outcomes)
        FROM learning.experience_streams WHERE stream_id=%s
        """,
        db.stream,
    )


@pytest.mark.gate("P09-T01")
@pytest.mark.gate("P09-T10")
@pytest.mark.gate("P09-T13")
@pytest.mark.chaos
def test_rollback_both_after_first_event_and_redeliver_exact_attempt(
    learning_database, encrypted_blobs, monkeypatch, record_property
):
    db = learning_database

    async def scenario():
        async with publication(db, encrypted_blobs) as p:
            acts = p.activities

            async def expire_first_delivery(goal, revision):
                env = p.environments[goal]
                gid = str(goal)
                async with locked_goal(acts.engine, gid) as state:
                    work = await state.execution(revision)
                    await work.claim_runtime(
                        work.work["patch"],
                        delivery=1,
                        image_digest=acts.runtime.sandbox.image_digest,
                    )
                env.info = replace(env.info, attempt=2)
                assert (await env.run(acts.run_task, TaskRequest(gid, revision, "patch"))).verified
                env.info = replace(env.info, attempt=1)
                assert (await env.run(acts.run_task, TaskRequest(gid, revision, "verify"))).verified

            monkeypatch.setattr(p, "complete_tasks", expire_first_delivery)
            goal, request = await verified_fixture_goal(p)
            with connect(db.admin) as admin:
                admin.execute(
                    """
                    CREATE FUNCTION learning.p09_test_disk_fault() RETURNS trigger
                    LANGUAGE plpgsql AS $body$
                    BEGIN
                        IF NEW.seq=2 THEN
                           RAISE EXCEPTION 'P09_TEST_LOCAL_DB_FAILURE' USING ERRCODE='40001';
                        END IF;
                        RETURN NEW;
                    END $body$;
                    CREATE TRIGGER p09_test_disk_fault AFTER INSERT ON learning.experience_outbox
                    FOR EACH ROW EXECUTE FUNCTION learning.p09_test_disk_fault();
                    """
                )
            try:
                # Failure is raised after event 1 and outcome 2 were both inserted.
                with pytest.raises(ApplicationError, match="STORAGE_UNAVAILABLE") as error:
                    await acts.finish_goal(request)
                assert error.value.type == "TRANSIENT" and not error.value.non_retryable
                assert "P09_TEST_LOCAL_DB_FAILURE" not in str(error.value)
                assert balances(db) == [(0, 0, 0)]
                assert rows(db, "SELECT count(*) FROM learning.requests") == [(0,)]
            finally:
                with connect(db.admin) as admin:
                    admin.execute("DROP TRIGGER p09_test_disk_fault ON learning.experience_outbox")
                    admin.execute("DROP FUNCTION learning.p09_test_disk_fault()")
            assert await acts.finish_goal(request) == "COMPLETED"
            assert await acts.finish_goal(request) == "COMPLETED"
            return goal

    goal = asyncio.run(scenario())
    assert balances(db) == [(2, 2, 2)]
    assert rows(
        db,
        """
        SELECT o.task_id,o.label,a.attempt_no,o.learning_eligible
        FROM verification.verified_outcomes o JOIN learning.experience_outbox q USING(outcome_id)
        JOIN tasks.task_attempts a ON a.id=o.final_attempt_id
        WHERE o.goal_id=%s ORDER BY q.seq
        """,
        goal,
    ) == [("patch", "success", 2, True), ("verify", "success", 1, True)]
    assert rows(
        db,
        "SELECT seq FROM learning.experience_outbox ORDER BY seq",
    ) == [(1,), (2,)]
    record_property("events_and_outcomes_after_real_db_rollback", 0)
    record_property("eligible_logical_outcomes_after_retry", 2)
    record_property("duplicate_finalizations_produced_events", 0)


@pytest.mark.gate("P09-T04")
@pytest.mark.gate("P09-T13")
@pytest.mark.security
def test_bad_scrub_is_quarantined_without_pii_or_losing_core_completion(
    learning_database, encrypted_blobs, monkeypatch, caplog, record_property
):
    db = learning_database
    sentinel = "synthetic-private-content@invalid.example"
    scrub = outbox.scrub_outcome
    injected = False

    def invalid_first(candidate):
        nonlocal injected
        if not injected:
            injected = True
            return scrub({**candidate, "raw_prompt": sentinel})
        return scrub(candidate)

    async def scenario():
        async with publication(db, encrypted_blobs) as p:
            goal, request = await verified_fixture_goal(p)
            # There is intentionally no learner or feed service at all in this test.
            monkeypatch.setattr(outbox, "scrub_outcome", invalid_first)
            assert await p.activities.finish_goal(request) == "COMPLETED"
            assert balances(db) == [(1, 1, 2)]
            [(quarantined,)] = rows(
                db, "SELECT outcome_id FROM learning.requests WHERE status='QUARANTINED'"
            )
            assert sentinel not in caplog.text
            assert not rows(
                db,
                "SELECT 1 FROM learning.experience_outbox WHERE canonical_json LIKE %s",
                (f"%{sentinel}%",),
            )
            assert not rows(
                db,
                "SELECT 1 FROM learning.requests qr WHERE row_to_json(qr)::text LIKE %s",
                (f"%{sentinel}%",),
            )
            # The trusted Verification workflow role retries the same authoritative outcome.
            monkeypatch.setattr(outbox, "scrub_outcome", scrub)
            async with p.activities.engine.begin() as conn:
                assert await outbox.emit_outcome(conn, UUID(str(quarantined))) == 2
            return goal

    goal = asyncio.run(scenario())
    assert injected and balances(db) == [(2, 2, 2)]
    assert rows(db, "SELECT status FROM goals.goals WHERE id=%s", goal) == [("COMPLETED",)]
    assert rows(db, "SELECT count(*) FROM learning.requests WHERE status='PUBLISHED'") == [(2,)]
    events = rows(
        db,
        "SELECT canonical_json::jsonb,digest FROM learning.experience_outbox ORDER BY seq",
    )
    assert all(digest(event) == event_hash for event, event_hash in events)
    assert [event["seq"] for event, _ in events] == [1, 2]
    record_property("invalid_outcomes_without_sequence_at_commit", 1)
    record_property("workflow_completed_without_learner", True)
    record_property("valid_same_outcome_repair_contiguous", True)


@pytest.mark.gate("P09-T10")
@pytest.mark.security
def test_reused_manifest_and_forged_success_never_become_learning_trials(
    learning_database, record_property
):
    db = learning_database
    goal = create_workflow_goal(db)
    gid = str(goal)

    async def scenario():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            acts = GoalActivities(engine)
            await acts.load_plan(gid)
            assert (await acts.run_task(TaskRequest(gid, 1, "inspect"))).verified
            plan = await acts.replan(gid, 1)
            assert plan.revision == 2 and plan.tasks[0].verified
            # This attempts to flip a known reused proof into a fresh verified success
            # before any second-revision outcome exists. An unrelated unique key can't mask it.
            with (
                connect(db.worker) as conn,
                pytest.raises(psycopg.errors.CheckViolation, match="OUTCOME_LINEAGE_REQUIRED"),
            ):
                conn.execute(
                    """
                    INSERT INTO verification.verified_outcomes(
                        outcome_id,project_id,goal_id,task_id,revision,logical_work_id,selection_id,
                        final_attempt_id,verification_rule_version,result_id,evidence_digest,
                        evidence_refs,reused_artifact,learning_eligible,label,test_passed,
                        criteria_passed,security_passed,exclusion_reason
                    )
                    SELECT gen_random_uuid(),s.project_id,s.goal_id,s.task_id,s.revision,
                           s.logical_work_id,s.selection_id,r.attempt_id,s.verification_rule_version,
                           r.id,r.evidence_digest,ARRAY['attempt:'||r.attempt_id::text,
                           'result:'||r.id::text,'digest:'||r.evidence_digest,
                           'reused:'||r.reused_from::text],
                           false,true,'success',true,true,true,'none'
                    FROM tasks.strategy_selections s JOIN tasks.task_results r USING(logical_work_id)
                    WHERE s.goal_id=%s AND s.revision=2 AND r.reused_from IS NOT NULL
                    """,
                    (goal,),
                )
            assert (await acts.run_task(TaskRequest(gid, 2, "inspect"))).verified
            assert (await acts.run_task(TaskRequest(gid, 2, "verify"))).verified
            assert await acts.finish_goal(FinishRequest(gid, 2, "VERIFY")) == "COMPLETED"
            async with locked_goal(engine, gid) as state:
                await record_outcomes(state, await state.execution(2))
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    assert balances(db) == [(0, 0, 3)]
    assert rows(db, "SELECT count(*) FROM learning.requests") == [(0,)]
    assert rows(
        db,
        """
        SELECT label,reused_artifact,exclusion_reason FROM verification.verified_outcomes
        WHERE goal_id=%s AND reused_artifact
        """,
        goal,
    ) == [("excluded", True, "reused_artifact")]
    record_property("reused_forged_manifest_trials", 0)
