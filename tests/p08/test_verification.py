"""P08 verification across real disposable DB, owner API, task leases and Git readback."""

import asyncio
import json
from dataclasses import replace
from uuid import UUID, uuid4

import psycopg
import pytest
from conftest import ROOT, connect, create_workflow_goal
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from p05_support import scoped
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p08_support import publication
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.exceptions import ApplicationError

from buddy.gateway.app import create_app
from buddy.goals.workflow import locked_goal
from buddy.verification.github import load_checks
from buddy.verification.outcomes import record_outcomes
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import FinishRequest, TaskRequest
from common.runtime_fixture import PATCH_DIGEST
from integrations.github.reconcile import GitReadback

pytestmark = [pytest.mark.integration, pytest.mark.security]


def rows(db, query, *args):
    with connect(db.admin) as conn:
        return conn.execute(query, args).fetchall()


def verification(db, goal):
    path = f"/api/v1/goals/{goal}/verification"
    with TestClient(create_app(db.settings, db.gateway)) as api:
        response = api.get(path, **scoped(db))
        assert response.status_code == 200, response.text
        assert api.get(path, **scoped(db, "b")).status_code == 404
        assert (
            api.get(
                path, headers=scoped(db, "b")["headers"], params=scoped(db)["params"]
            ).status_code
            == 404
        )
        assert api.get(path, params=scoped(db)["params"]).status_code == 401
        assert api.get(f"/api/v1/goals/{uuid4()}/verification", **scoped(db)).status_code == 404
    data = response.json()
    assert set(data) == {"goal_id", "status", "outcomes", "receipts"}
    assert data["goal_id"] == str(goal)
    for forbidden in (
        "calc.py",
        "canonical_json",
        "object_ref",
        "key_ref",
        "credential",
        "title",
        "body",
    ):
        assert forbidden not in response.text
    schema = Draft202012Validator(
        json.loads((ROOT / "contracts/verified-outcome.schema.json").read_bytes()),
        format_checker=FormatChecker(),
    )
    for outcome in data["outcomes"]:
        schema.validate(outcome)
        assert outcome["goal_id"] == str(goal) and outcome["project_id"] == str(db.project_a)
    return data


@pytest.mark.gate("P08-T09")
@pytest.mark.contract
def test_p08_t09_manifest_replan_preserves_proof_without_new_trial(
    github_database, record_property
):
    db = github_database
    goal = create_workflow_goal(db)
    gid = str(goal)
    assert verification(db, goal)["outcomes"] == []

    async def scenario():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            acts = GoalActivities(engine)
            await acts.load_plan(gid)
            assert (await acts.run_task(TaskRequest(gid, 1, "inspect"))).verified
            plan = await acts.replan(gid, 1)
            assert plan.revision == 2 and plan.tasks[0].verified
            # Before Verification has written this revision, even a worker
            # cannot claim a successful trial for reused evidence or substitute
            # another attempt reference. These failures must not rely on a
            # duplicate unique key.
            for forged in (True, False):
                with connect(db.worker) as conn, pytest.raises(psycopg.errors.CheckViolation):
                    conn.execute(
                        """
                        INSERT INTO verification.verified_outcomes(
                            outcome_id,project_id,goal_id,task_id,revision,logical_work_id,selection_id,
                            final_attempt_id,verification_rule_version,result_id,evidence_digest,
                            evidence_refs,reused_artifact,learning_eligible,label,test_passed,
                            criteria_passed,security_passed,exclusion_reason)
                        SELECT gen_random_uuid(),s.project_id,s.goal_id,s.task_id,s.revision,
                               s.logical_work_id,s.selection_id,r.attempt_id,s.verification_rule_version,
                               r.id,r.evidence_digest,ARRAY['attempt:'||gen_random_uuid()::text],
                               NOT %s,%s,CASE WHEN %s THEN 'success' ELSE 'excluded' END,
                               %s,%s,%s,CASE WHEN %s THEN 'none' ELSE 'reused_artifact' END
                        FROM tasks.strategy_selections s JOIN tasks.task_results r USING(logical_work_id)
                        WHERE s.goal_id=%s AND s.revision=2 AND r.reused_from IS NOT NULL
                    """,
                        (forged,) * 7 + (goal,),
                    )
            # Re-delivering the reused task cannot turn it into a new execution.
            assert (await acts.run_task(TaskRequest(gid, 2, "inspect"))).verified
            assert (await acts.run_task(TaskRequest(gid, 2, "verify"))).verified
            async with locked_goal(engine, gid) as state:
                work = await state.execution(2)
                await record_outcomes(state, work)
                await record_outcomes(state, work)
            request = FinishRequest(gid, 2, "VERIFY")
            assert await acts.finish_goal(request) == "COMPLETED"
            assert await acts.finish_goal(request) == "COMPLETED"
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    page = verification(db, goal)
    assert page["status"] == "COMPLETED" and not page["receipts"]
    original, reuse, review = page["outcomes"]
    assert original["task_id"] == reuse["task_id"] == "inspect"
    assert original["logical_work_id"] != reuse["logical_work_id"]
    assert review["task_id"] == "verify"
    assert not original["reused_artifact"] and reuse["reused_artifact"]
    assert reuse["exclusion_reason"] == "reused_artifact"
    assert original["exclusion_reason"] == review["exclusion_reason"] == "unsupported_context"
    assert all(not o["learning_eligible"] and o["label"] == "excluded" for o in page["outcomes"])
    [(result, previous)] = rows(
        db,
        "SELECT id,reused_from FROM tasks.task_results WHERE goal_id=%s AND reused_from IS NOT NULL",
        goal,
    )
    assert f"result:{previous}" in original["evidence_refs"]
    assert {f"result:{result}", f"reused:{previous}"} <= set(reuse["evidence_refs"])
    # Gateway has only a scoped read projection; even Verification cannot overwrite history.
    for role in (db.gateway, db.worker, db.executor, db.provider, db.github_reader):
        with connect(role) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE verification.verified_outcomes SET label='success'")
    with connect(db.gateway) as conn:
        assert not conn.execute(
            "SELECT * FROM verification.owner_outcomes(%s,%s,%s)", (db.project_b, uuid4(), goal)
        ).fetchall()
    record_property("reused_excluded_trials", 1)
    record_property("manifest_test_labels_invented", 0)


@pytest.mark.gate("P08-T09")
def test_p08_t09_sql_refuses_premature_and_unproved_outcomes(github_database):
    db = github_database
    goal = create_workflow_goal(db)
    request = TaskRequest(str(goal), 1, "inspect")

    def reject(label, task_status, check):
        with connect(db.worker) as conn:
            assert conn.execute(
                "SELECT status FROM tasks.tasks WHERE goal_id=%s AND task_id='inspect'",
                (goal,),
            ).fetchone() == (task_status,)
            with pytest.raises(psycopg.errors.CheckViolation, match=check):
                conn.execute(
                    """
                    INSERT INTO verification.verified_outcomes(
                        outcome_id,project_id,goal_id,task_id,revision,logical_work_id,selection_id,
                        final_attempt_id,verification_rule_version,result_id,evidence_digest,
                        evidence_refs,reused_artifact,learning_eligible,label,exclusion_reason
                    )
                    SELECT gen_random_uuid(),s.project_id,s.goal_id,s.task_id,s.revision,
                           s.logical_work_id,s.selection_id,a.id,s.verification_rule_version,
                           r.id,r.evidence_digest,ARRAY['attempt:'||a.id::text] ||
                           CASE WHEN r.id IS NULL THEN ARRAY[]::text[]
                           ELSE ARRAY['result:'||r.id::text,'digest:'||r.evidence_digest] END,
                           false,%s<>'excluded',%s,
                           CASE WHEN %s='excluded' THEN 'unsupported_context' ELSE 'none' END
                    FROM tasks.strategy_selections s
                    JOIN tasks.task_attempts a USING(goal_id,revision,task_id)
                    LEFT JOIN tasks.task_results r ON r.attempt_id=a.id
                    WHERE s.goal_id=%s AND s.task_id='inspect' AND a.status=%s
                    """,
                    (label, label, label, goal, task_status),
                )
            conn.rollback()

    async def scenario():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            acts = GoalActivities(engine, fixture=FixtureBehavior(transient_task="inspect"))
            await acts.load_plan(str(goal))
            with pytest.raises(ApplicationError, match="TRANSIENT_CONNECTION"):
                await acts.run_task(request)
            reject("excluded", "RETRY_WAIT", "OUTCOME_LINEAGE_REQUIRED")
            assert (await acts.run_task(request)).verified
            for label in ("denied", "unknown"):
                reject(label, "COMPLETED", "verified_outcomes_label_check")
            async with locked_goal(engine, str(goal)) as state:
                await record_outcomes(state, await state.execution(1))
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    [outcome] = verification(db, goal)["outcomes"]
    assert outcome["label"] == "excluded" and not outcome["learning_eligible"]


@pytest.mark.gate("P08-T09")
@pytest.mark.e2e
def test_p08_t09_lost_attempt_then_exact_retry_one_outcome_and_receipts(
    github_database, encrypted_blobs, monkeypatch, record_property
):
    db = github_database

    async def scenario():
        async with publication(db, encrypted_blobs) as p:
            acts = p.activities

            async def redeliver(goal, revision):
                # Simulate loss *after* the first durable claim, then redeliver using
                # the real activity retirement/cleanup path and isolated second launch.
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

            monkeypatch.setattr(p, "complete_tasks", redeliver)
            goal = await p.create()
            branch = await p.propose(goal, approve=True)
            assert await p.executor.execute(str(branch)) == "SUCCEEDED"
            pull = await p.propose(goal, approve=True)
            assert await p.executor.execute(str(pull)) == "SUCCEEDED"
            async with locked_goal(acts.engine, str(goal)) as state:
                work = await state.execution(1)
                checks = await load_checks(state, work, require_pr=True)
                assert checks is not None
            assert await checks.verify(GitReadback(db.github_reader.url()))
            assert not await checks.verify(None)
            request = FinishRequest(str(goal), 1, "VERIFY")
            assert await acts.finish_goal(request) == "COMPLETED"
            assert await acts.finish_goal(request) == "COMPLETED"
            return goal, branch, pull

    goal, branch, pull = asyncio.run(scenario())
    data = verification(db, goal)
    assert data["status"] == "COMPLETED"
    assert rows(
        db, "SELECT task_id,attempt_no,status FROM tasks.task_attempts ORDER BY task_id,attempt_no"
    ) == [("patch", 1, "SUPERSEDED"), ("patch", 2, "COMPLETED"), ("verify", 1, "COMPLETED")]
    assert rows(db, "SELECT count(*) FROM audit.audit_events WHERE event='verified_outcome'") == [
        (2,)
    ]
    proven = rows(
        db,
        """
        SELECT o.task_id,o.outcome_id,s.selection_id,s.logical_work_id,a.id,r.id,r.evidence_digest,
               l.artifact_id, l.sha256, e.baseline_exit_code,e.post_exit_code
          FROM verification.verified_outcomes o
          JOIN tasks.strategy_selections s USING(logical_work_id,selection_id,task_id,revision)
          JOIN tasks.task_results r ON (r.id,r.logical_work_id)=(o.result_id,s.logical_work_id)
          JOIN tasks.task_attempts a ON (a.id,a.evidence_ref)=(o.final_attempt_id,r.id)
          JOIN tasks.runtime_evidence e ON (e.result_id,e.attempt_id)=(r.id,a.id)
          JOIN artifacts.links l ON (l.outcome_id,l.attempt_id)=(r.id,a.id)
         WHERE o.goal_id=%s AND l.link_type='OUTCOME' AND l.role='diff'
           AND o.verification_rule_version=s.verification_rule_version
           AND o.evidence_digest=r.evidence_digest AND r.verified AND a.status='COMPLETED'
         ORDER BY o.task_id
    """,
        goal,
    )
    assert [r[0] for r in proven] == ["patch", "verify"]
    for outcome, row in zip(data["outcomes"], proven, strict=True):
        task, oid, selection, work, attempt, result, digest, artifact, patch, before, after = row
        assert (patch, before, after) == (PATCH_DIGEST, 1, 0)
        assert outcome["task_id"] == task
        assert (
            UUID(outcome["outcome_id"]),
            UUID(outcome["selection_id"]),
            UUID(outcome["logical_work_id"]),
            UUID(outcome["final_attempt_id"]),
        ) == (oid, selection, work, attempt)
        assert outcome["label"] == "success" and outcome["learning_eligible"]
        assert all(outcome[k] for k in ("test_passed", "criteria_passed", "security_passed"))
        assert set(outcome["evidence_refs"]) == {
            f"attempt:{attempt}",
            f"result:{result}",
            f"digest:{digest}",
            f"artifact:{artifact}",
        }
    effects = rows(
        db,
        """
        SELECT r.action_id, r.operation,r.action_hash,r.receipt_digest,r.artifact_id,r.branch_action_id
        FROM executor.github_receipts r
        JOIN executor.action_ledger l USING(action_id,action_hash,receipt_digest,fence)
        JOIN fake_provider.github_effects e USING(action_id,action_hash,receipt_digest,fence)
        WHERE l.state='SUCCEEDED' AND r.goal_id=%s AND r.result_id=%s AND r.attempt_id=%s
        ORDER BY r.operation='github.create_pull_request'
    """,
        goal,
        proven[1][5],
        proven[1][4],
    )
    assert [(row[0], row[5]) for row in effects] == [(branch, None), (pull, branch)]
    assert data["receipts"] == [
        dict(
            action_id=str(key),
            operation=op,
            action_hash=digest,
            receipt_digest=receipt,
            artifact_id=str(artifact),
            revision=1,
        )
        for key, op, digest, receipt, artifact, _ in effects
    ]
    assert all(row[4] == proven[1][7] for row in effects)
    record_property("attempts", 3)
    record_property("unique_eligible_task_outcomes", 2)
    record_property("linked_external_receipts", 2)


@pytest.mark.gate("P08-T05")
@pytest.mark.parametrize("invalid", ["failing_replay", "inaccurate_reviewer"])
def test_p08_t05_independent_check_rejects_bad_attempt_before_any_write(
    github_database, encrypted_blobs, invalid, monkeypatch, record_property
):
    db = github_database
    injected = []

    async def scenario():
        async with publication(db, encrypted_blobs) as p:
            acts = p.activities
            runtime = acts.runtime
            replay = runtime.sandbox.run
            runner = runtime.runner.run

            async def replay_with_failure(spec):
                result = await replay(spec)
                # FixtureRunner received its own launch-only capability before
                # this fault was installed. Its passing report is not enough.
                if spec.role == "Builder":
                    injected.append(spec.attempt_id)
                    return replace(result, post_exit_code=1)
                return result

            async def inaccurate_reviewer(spec):
                result = await runner(spec)
                if spec.role == "Reviewer":
                    injected.append(spec.attempt_id)
                    return replace(result, report=replace(result.report, patch_digest="0" * 64))
                return result

            if invalid == "failing_replay":
                monkeypatch.setattr(runtime.sandbox, "run", replay_with_failure)
            else:
                monkeypatch.setattr(runtime.runner, "run", inaccurate_reviewer)
            with pytest.raises(ApplicationError, match="INVALID_EVIDENCE"):
                await p.create()
            [goal] = p.environments
            assert (await acts.refresh_goal(str(goal))).action_id is None
            # No caller-supplied "success" can cause the verifier to publish.
            final = await acts.finish_goal(FinishRequest(str(goal), 1, "FAILED"))
            assert final == ("FAILED" if invalid == "failing_replay" else "PARTIAL")
            return goal

    goal = asyncio.run(scenario())
    data = verification(db, goal)
    [failed] = injected
    outcomes = {UUID(row["final_attempt_id"]): row for row in data["outcomes"]}
    assert outcomes[failed]["label"] == "excluded"
    assert outcomes[failed]["exclusion_reason"] == "ineligible_provenance"
    assert not outcomes[failed]["learning_eligible"]
    assert outcomes[failed]["test_passed"] is None
    assert sum(o["learning_eligible"] for o in data["outcomes"]) == int(
        invalid == "inaccurate_reviewer"
    )
    assert data["receipts"] == []
    assert not rows(db, "SELECT 1 FROM policy.action_proposals")
    assert not rows(db, "SELECT 1 FROM executor.action_ledger")
    assert not rows(db, "SELECT 1 FROM fake_provider.github_effects")
    record_property("invalid_attempt", invalid)
    record_property("protected_dispatches", 0)


@pytest.mark.gate("P08-T05")
@pytest.mark.parametrize("changed", ["branch", "pr_text"])
def test_p08_t05_fenced_success_is_not_enough_if_current_target_changed(
    github_database, encrypted_blobs, changed, record_property
):
    db = github_database

    async def scenario():
        async with publication(db, encrypted_blobs) as p:
            goal = await p.create()
            branch = await p.propose(goal, approve=True)
            assert await p.executor.execute(str(branch)) == "SUCCEEDED"
            if changed == "branch":
                with connect(db.admin) as conn:
                    conn.execute(
                        "UPDATE fake_provider.github_effects SET commit_sha=repeat('1',40) WHERE action_id=%s",
                        (branch,),
                    )
                assert (await p.activities.refresh_goal(str(goal))).action_id is None
                assert not rows(
                    db,
                    "SELECT 1 FROM policy.action_proposals WHERE operation='github.create_pull_request'",
                )
            else:
                pull = await p.propose(goal, approve=True)
                assert await p.executor.execute(str(pull)) == "SUCCEEDED"
                with connect(db.admin) as conn:
                    conn.execute(
                        "UPDATE fake_provider.github_effects SET title='Changed after creation' WHERE action_id=%s",
                        (pull,),
                    )
            assert (
                await p.activities.finish_goal(FinishRequest(str(goal), 1, "VERIFY"))
                == "REQUIRES_REVIEW"
            )
            return goal

    goal = asyncio.run(scenario())
    result = verification(db, goal)
    assert result["status"] == "REQUIRES_REVIEW"
    assert len(result["receipts"]) == (1 if changed == "branch" else 2)
    assert len(result["outcomes"]) == 2
    # A changed remote target does not rewrite history about the actual local test runs.
    assert all(o["label"] == "success" for o in result["outcomes"])
    record_property("changed_remote", changed)
    record_property("verified_goal_success", False)
