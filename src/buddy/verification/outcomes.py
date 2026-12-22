"""One immutable task evaluation per selection, not per attempt, action or goal."""

from uuid import uuid4

from sqlalchemy import text

from buddy.audit.repository import append_audit
from buddy.goals.workflow import GoalState
from buddy.learning_boundary.outbox import emit_outcome
from buddy.plans.validation import PlanRejected
from buddy.tasks.execution import Execution
from buddy.tasks.runtime import archived_digest
from buddy.verification.failures import confirmed_failure
from common.runtime_fixture import PATCH_DIGEST


async def record_outcomes(state: GoalState, work: Execution) -> None:
    """Compose with the locked, fenced Tasks transaction, including a superseded plan.

    No agent- or workflow-provided predicate, result identity or label is accepted.
    P04's manifest check is not a test run. Reuse, unavailable proof, and generic
    INVALID_EVIDENCE (also used for timeouts) are never invented test results. Only a
    persisted, independently confirmed failing check of the final attempt is a failure.
    An unattempted task has no final_attempt_id and hence no evaluation.
    """
    if not await state.conn.scalar(
        text("SELECT to_regclass('goals.github_publish_requirements') IS NOT NULL")
    ):
        return  # Replaying the frozen pre-P08 migrations.
    p09_available = await state.conn.scalar(text("SELECT to_regnamespace('learning') IS NOT NULL"))
    failures_available = await state.conn.scalar(
        text("SELECT to_regclass('verification.failure_evidence') IS NOT NULL")
    )
    goal = state.goal
    if (
        work.conn is not state.conn
        or work.project != goal.project_id
        or work.context.goal_id != goal.id
        or work.context.revision != state.revision
        or work.draft != goal.draft_digest
    ):
        raise PlanRejected("VERIFICATION_SCOPE_MISMATCH")
    rows = await state.conn.execute(
        text("""
            SELECT t.task_id, t.status, t.fence, a.id AS attempt_id, a.status AS attempt_status,
                   r.id AS result_id, r.evidence_digest, r.reused_from,
                   r.verified AND r.valid_until>clock_timestamp() AS fresh,
                   l.artifact_id,l.sha256,
                   o.outcome_id AS prior, o.final_attempt_id AS prior_attempt
            FROM tasks.tasks t
            JOIN tasks.strategy_selections s USING(project_id,goal_id,revision,task_id)
            JOIN LATERAL (
                SELECT id,status,evidence_ref,fence FROM tasks.task_attempts
                WHERE project_id=t.project_id AND goal_id=t.goal_id
                  AND revision=t.revision AND task_id=t.task_id
                ORDER BY fence DESC LIMIT 1
            ) a ON a.status<>'RUNNING'
            LEFT JOIN tasks.task_results r ON (r.id,r.attempt_id,r.logical_work_id)
                                              =(a.evidence_ref,a.id,s.logical_work_id)
            LEFT JOIN artifacts.links l ON (l.outcome_id,l.attempt_id,l.actor_id)
                                           =(r.id,a.id,:actor) AND l.link_type='OUTCOME'
            LEFT JOIN verification.verified_outcomes o ON o.logical_work_id=s.logical_work_id
            WHERE t.project_id=:project AND t.goal_id=:goal AND t.revision=:revision
              AND t.status IN ('COMPLETED','FAILED','CANCELLED','DENIED','REQUIRES_REVIEW')
            ORDER BY t.task_id
        """),
        {**work.scope, "actor": goal.actor_id},
    )
    for row in rows:
        item = work.work[row.task_id]
        if row.status != item.status or row.fence != item.fence:
            raise PlanRejected("STALE_VERIFICATION")
        if row.prior:
            if row.attempt_id != row.prior_attempt:
                raise PlanRejected("STALE_VERIFICATION")
            continue  # Immutable as-of evaluation; expiry later cannot relabel history.
        refs = [f"attempt:{row.attempt_id}"]
        if row.result_id:
            refs.extend((f"result:{row.result_id}", f"digest:{row.evidence_digest}"))
        if row.reused_from:
            refs.append(f"reused:{row.reused_from}")
        if row.artifact_id:
            refs.append(f"artifact:{row.artifact_id}")
        # A validated RunTaskSpec binds the exact read-only/no-network sandbox,
        # tool allowlist, image and source. The archived replay binds the failing
        # baseline, passing post-test and *only* the approved arithmetic diff.
        reason = "ineligible_provenance"
        label, digest = "excluded", row.evidence_digest
        if row.reused_from:
            reason = "reused_artifact"
        elif not work.context.is_runtime:
            reason = "unsupported_context"
        elif (
            row.status == row.attempt_status == "COMPLETED"
            and item.proof
            and row.fresh
            and item.proof.id == row.result_id
            and item.proof.attempt_id == row.attempt_id
            and item.proof.digest == row.evidence_digest
            and (not state.requires_context or (row.artifact_id and row.sha256 == PATCH_DIGEST))
            and await archived_digest(work, item, item.proof.id) == row.evidence_digest
        ):
            reason, label = "none", "success"
        elif (
            failures_available
            and row.status == row.attempt_status == "FAILED"
            and row.result_id is None
            and (
                failed := await confirmed_failure(
                    state.conn,
                    {
                        "attempt_id": row.attempt_id,
                        "project_id": goal.project_id,
                        "goal_id": goal.id,
                        "plan_revision": state.revision,
                        "task_id": row.task_id,
                        "fence": row.fence,
                        "logical_work_id": item.selection.logical_work_id,
                        "selection_id": item.selection.selection_id,
                        "strategy_id": item.selection.strategy_id,
                        "verification_rule_version": item.selection.verification_rule_version,
                    },
                    work.draft,
                    work.dependencies(item),
                )
            )
        ):
            reason, label, digest = "none", "failure", failed
            refs.append(f"digest:{failed}")
        eligible = reason == "none"
        selection = item.selection
        outcome_id = uuid4()
        await state.conn.execute(
            text("""
                INSERT INTO verification.verified_outcomes(
                    outcome_id,project_id,goal_id,revision,task_id,logical_work_id,selection_id,
                    final_attempt_id,result_id,evidence_digest,verification_rule_version,
                    evidence_refs,reused_artifact,learning_eligible,label,test_passed,
                    criteria_passed,security_passed,exclusion_reason
                ) VALUES (
                    :outcome,:project,:goal,:revision,:task,:work,:selection,
                    :attempt,:result,:digest,:rule,:refs,:reused,:eligible,:label,
                    :passed,:others,:others,:reason
                )
            """),
            {
                **work.scope,
                "task": row.task_id,
                "outcome": outcome_id,
                "work": selection.logical_work_id,
                "selection": selection.selection_id,
                "attempt": row.attempt_id,
                "result": row.result_id,
                "digest": digest,
                "rule": selection.verification_rule_version,
                "refs": refs,
                "reused": row.reused_from is not None,
                "eligible": eligible,
                "label": label,
                "passed": label == "success" if eligible else None,
                # A failing test says nothing trustworthy about the other checks.
                "others": True if label == "success" else None,
                "reason": reason,
            },
        )
        if eligible and p09_available:
            await emit_outcome(state.conn, outcome_id)
        await append_audit(
            state.conn,
            uuid4(),
            "verified_outcome",
            "allowed",
            project_id=goal.project_id,
            target_id=outcome_id,
        )
