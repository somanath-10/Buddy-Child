"""Verification's append-only record of an independently confirmed failing check."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.verification.runtime import FailedReceipt, failure_digest, verify_failure
from common.runtime_fixture import RunTaskSpec


async def record_failure(
    conn: AsyncConnection,
    spec: RunTaskSpec,
    output: object,
    draft_digest: str,
    dependencies: dict[str, str],
) -> bool:
    """Compose with Tasks' locked resolve, before it ends this RUNNING attempt.

    False means there is no trustworthy failure: the caller records its ordinary
    INVALID_EVIDENCE attempt and no learner sample can follow.
    """
    digest = verify_failure(output, spec, draft_digest, dependencies)
    if digest is None or type(output) is not FailedReceipt:
        return False
    check = output.check
    saved = await conn.scalar(
        text("""
            INSERT INTO verification.failure_evidence
                (attempt_id,goal_id,spec_digest,input_digest,output_digest,patch_digest,
                 image_digest,environment_digest,baseline_exit_code,post_exit_code,evidence_digest)
            SELECT attempt_id,goal_id,spec_digest,:input,:output,:patch,:image,
                   :environment,:baseline,:post,:evidence
            FROM tasks.runtime_specs
            WHERE attempt_id=:attempt AND spec_digest=:digest AND deadline>clock_timestamp()
            RETURNING attempt_id
        """),
        {
            "attempt": spec.attempt_id,
            "digest": spec.digest,
            "input": check.input_digest,
            "output": check.output_digest,
            "patch": check.patch_digest,
            "image": check.image_digest,
            "environment": check.environment_digest,
            "baseline": check.baseline_exit_code,
            "post": check.post_exit_code,
            "evidence": digest,
        },
    )
    return saved is not None


async def confirmed_failure(
    conn: AsyncConnection,
    pins: dict[str, object],
    draft_digest: str,
    dependencies: dict[str, str],
) -> str | None:
    """Rebuild a final attempt's failure digest from its stored dispatch and check."""
    row = (
        await conn.execute(
            text("""
                SELECT s.spec,f.spec_digest,f.output_digest,f.patch_digest,f.evidence_digest
                FROM verification.failure_evidence f
                JOIN tasks.runtime_specs s USING (attempt_id,goal_id,spec_digest)
                WHERE f.attempt_id=:attempt AND f.verified_at BETWEEN s.issued_at AND s.deadline
            """),
            {"attempt": pins["attempt_id"]},
        )
    ).one_or_none()
    if row is None:
        return None
    try:
        spec = RunTaskSpec.from_wire(row.spec)
    except ValueError:
        return None
    if (
        spec.digest != row.spec_digest
        or any(getattr(spec, name) != value for name, value in pins.items())
        or dependencies.keys() != ({"patch"} if spec.role == "Reviewer" else set())
    ):
        return None
    digest = failure_digest(
        spec,
        draft_digest,
        dependencies,
        patch_digest=row.patch_digest,
        output_digest=row.output_digest,
    )
    return digest if digest == row.evidence_digest else None
