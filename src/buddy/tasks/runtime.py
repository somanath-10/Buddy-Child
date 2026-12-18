"""Tasks' private dispatch and report store. The caller holds the scoped goal lock."""

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import text

from buddy.plans.validation import PlanRejected, canonical_json, runtime_spec
from buddy.verification.runtime import VerifiedReceipt, runtime_digest
from common.runtime_fixture import OUTPUT_DIGEST, PATCH_DIGEST, RunTaskSpec

if TYPE_CHECKING:
    from buddy.tasks.execution import Attempt, Execution, Work


def _spec(
    work: "Execution",
    item: "Work",
    attempt_id: UUID,
    version: int,
    deadline: datetime,
    image_digest: str,
) -> RunTaskSpec:
    # No launch parameters, roles or resource limits come from a runner response.
    return runtime_spec(
        context=work.context,
        project_id=work.project,
        task=item.task,
        selection=item.selection,
        attempt_id=attempt_id,
        fence=item.fence,
        task_version=version,
        deadline=deadline,
        image_digest=image_digest,
        patch_digest=PATCH_DIGEST if item.task.depends_on else None,
    )


async def authorize(work: "Execution", item: "Work", image_digest: str) -> None:
    """A stale lease may be inspected for cleanup, never reissued or resolved."""
    active = await work.conn.scalar(
        text("""
            SELECT 1 FROM goals.goals g JOIN plans.plan_revisions p
              ON (p.goal_id,p.project_id)=(g.id,g.project_id)
            WHERE g.id=:goal AND g.project_id=:project AND g.status='RUNNING'
              AND p.revision=:revision AND p.status='ACTIVE' AND p.registry_manifest_id=:manifest
              AND NOT EXISTS (SELECT 1 FROM goals.fixture_publish_requirements f
                              WHERE f.goal_id=g.id)
        """),
        {**work.scope, "manifest": work.context.registry_manifest_id},
    )
    if not active:
        raise PlanRejected("STALE_REVISION")
    for name in item.task.depends_on:
        parent = work.work[name].proof
        if not parent or not await work.conn.scalar(
            text("""
                SELECT 1 FROM tasks.runtime_evidence e JOIN tasks.task_results r
                  ON r.id=e.result_id AND r.attempt_id=e.attempt_id
                WHERE e.goal_id=:goal AND r.project_id=:project AND r.revision=:revision
                  AND r.task_id=:name AND r.id=:id AND r.evidence_digest=:digest
                  AND r.verified AND r.valid_until>clock_timestamp()
                  AND e.image_digest=:image AND e.patch_digest=:patch
            """),
            {
                **work.scope,
                "name": name,
                "id": parent.id,
                "digest": parent.digest,
                "image": image_digest,
                "patch": PATCH_DIGEST,
            },
        ):
            raise PlanRejected("DEPENDENCY_NOT_VERIFIED")


async def issue(
    work: "Execution", item: "Work", attempt: "Attempt", image_digest: str
) -> RunTaskSpec:
    deadline = (
        await work.conn.execute(text("SELECT clock_timestamp() + INTERVAL '20 seconds'"))
    ).scalar_one()
    spec = _spec(work, item, attempt.id, attempt.version, deadline, image_digest)
    await work.conn.execute(
        text("""
            INSERT INTO tasks.runtime_specs
                (attempt_id,goal_id,project_id,revision,task_id,logical_work_id,
                 spec_digest,spec,deadline)
            VALUES (:attempt,:goal,:project,:revision,:task,:work,
                    :digest,CAST(:spec AS jsonb),:deadline)
        """),
        {
            **work.args(item),
            "attempt": attempt.id,
            "work": item.selection.logical_work_id,
            "digest": spec.digest,
            "spec": canonical_json(spec.to_wire()),
            "deadline": deadline,
        },
    )
    return spec


async def binding(work: "Execution", item: "Work", *, result: UUID | None = None) -> RunTaskSpec:
    """Rebuild trusted pins for the current attempt or its archived proof.

    Reading a lease, including an expired one for cleanup, does not renew it.
    A successful terminal task traversed RUNNING -> VERIFYING -> COMPLETED.
    """
    archived = result is not None
    row = (
        await work.conn.execute(
            text("""
                SELECT s.spec,s.spec_digest,s.deadline,a.id
                FROM tasks.runtime_specs s
                JOIN tasks.task_attempts a ON a.id=s.attempt_id
                JOIN tasks.tasks t ON (t.project_id,t.goal_id,t.revision,t.task_id)
                    = (s.project_id,s.goal_id,s.revision,s.task_id)
                WHERE s.project_id=:project AND s.goal_id=:goal AND s.revision=:revision
                  AND s.task_id=:task AND s.logical_work_id=:work
                  AND a.fence=:fence AND t.fence=a.fence AND t.version=:version
                  AND a.status=:status AND t.status=:status
                  AND a.evidence_ref IS NOT DISTINCT FROM CAST(:result AS uuid)
            """),
            {**work.args(item), "work": item.selection.logical_work_id, "result": result},
        )
    ).one_or_none()
    if not row or item.status != ("COMPLETED" if archived else "RUNNING"):
        raise PlanRejected("STALE_ATTEMPT")
    try:
        pinned = RunTaskSpec.from_wire(row.spec)
        expected = _spec(
            work,
            item,
            row.id,
            item.version - (2 if archived else 0),
            row.deadline,
            pinned.image_digest,
        )
    except ValueError:
        raise PlanRejected("INVALID_RUNTIME_BINDING") from None
    if pinned != expected or pinned.digest != row.spec_digest:
        raise PlanRejected("INVALID_RUNTIME_BINDING")
    return expected


async def record(
    work: "Execution", result_id: UUID, spec: RunTaskSpec, receipt: VerifiedReceipt
) -> None:
    """Write only a separately checked receipt, atomically with its task result."""
    check = receipt.check
    saved = await work.conn.scalar(
        text("""
            INSERT INTO tasks.runtime_evidence
                (result_id,attempt_id,goal_id,spec_digest,input_digest,output_digest,
                 patch_digest,image_digest,environment_digest,baseline_exit_code,
                 post_exit_code,turns)
            SELECT :result,attempt_id,goal_id,spec_digest,:input,:output,:patch,:image,
                   :environment,:baseline,:post,:turns
            FROM tasks.runtime_specs
            WHERE attempt_id=:attempt AND spec_digest=:digest AND deadline>clock_timestamp()
            RETURNING result_id
        """),
        {
            "result": result_id,
            "attempt": spec.attempt_id,
            "digest": spec.digest,
            "input": check.input_digest,
            "output": check.output_digest,
            "patch": check.patch_digest,
            "image": check.image_digest,
            "environment": check.environment_digest,
            "baseline": check.baseline_exit_code,
            "post": check.post_exit_code,
            "turns": receipt.result.turns,
        },
    )
    if not saved:
        raise PlanRejected("STALE_ATTEMPT")


async def archived_digest(work: "Execution", item: "Work", result: UUID) -> str | None:
    """Do not elevate a historical task_results flag or re-run a synthetic success."""
    dependencies = work.dependencies(item)
    if set(item.task.depends_on) != dependencies.keys():
        return None
    try:
        spec = await binding(work, item, result=result)
    except PlanRejected:
        return None
    valid = await work.conn.scalar(
        text("""
            SELECT 1 FROM tasks.runtime_evidence e
            JOIN tasks.runtime_specs s USING (attempt_id,goal_id,spec_digest)
            WHERE result_id=:result AND attempt_id=:attempt AND spec_digest=:digest
              AND input_digest=:input AND output_digest=:output AND patch_digest=:patch
              AND image_digest=:image AND environment_digest=:environment
              AND baseline_exit_code=1 AND post_exit_code=0 AND turns=:turns
              AND e.verified_at BETWEEN s.issued_at AND s.deadline
        """),
        {
            "result": result,
            "attempt": spec.attempt_id,
            "digest": spec.digest,
            "input": spec.input_digest,
            "output": OUTPUT_DIGEST,
            "patch": PATCH_DIGEST,
            "image": spec.image_digest,
            "environment": spec.environment_digest,
            "turns": spec.max_turns,
        },
    )
    return runtime_digest(spec, work.draft, dependencies) if valid else None
