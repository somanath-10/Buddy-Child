"""End verification: independently prove the exact effect, not a worker response."""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import text

from buddy.goals.workflow import GoalState
from buddy.policy.canonical import Action, GithubOperation, action_hash, expected_receipt
from buddy.policy.engine import github_action
from buddy.policy.service import get_action
from buddy.tasks.execution import Execution
from common.runtime_fixture import PATCH_BYTES
from integrations.github.objects import SOURCE_SHA256, build_commit
from integrations.provider_types import ProviderResult, ProviderState, ReadUnavailable

if TYPE_CHECKING:
    from integrations.github.reconcile import GitReadback

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Receipt:
    action: Action
    approval_id: UUID
    fence: int
    digest: str


@dataclass(frozen=True, slots=True)
class PublicationChecks:
    """Local Activity value only. Compare a fresh snapshot again after provider I/O."""

    artifact_id: UUID
    result_id: UUID
    attempt_id: UUID
    evidence_digest: str
    receipts: tuple[_Receipt, ...]

    async def verify(self, reader: "GitReadback | None") -> bool:
        if reader is None or not self.receipts:
            return False
        for receipt in self.receipts:
            action = receipt.action
            try:
                result = await reader.reconcile(
                    action, action.payload.target_id, action_hash(action), receipt.fence
                )
            except ReadUnavailable:
                raise
            except Exception as error:
                # Outages arrive as ReadUnavailable above. Anything else is unexpected: it
                # still proves nothing, but is logged by type only so it is not silently
                # mistaken for a mismatch. Never serialize DSN/error text to Temporal.
                _LOG.warning("github_readback_failed error=%s", type(error).__name__)
                return False
            if (
                type(result) is not ProviderResult
                or result.state is not ProviderState.SUCCEEDED
                or result.receipt_digest != receipt.digest
            ):
                return False
        return True


async def load_checks(
    state: GoalState, work: Execution, *, require_pr: bool
) -> PublicationChecks | None:
    """Use the validated plan, both independent tests and immutable receipt chains.

    A revoked/expired grant cannot authorize a new call. For a historical effect,
    verify that the exact approval was valid at dispatch, *not* that it is still
    usable. The workflow separately determines the goal status.
    """
    goal = state.goal
    if (
        work.conn is not state.conn
        or work.context.goal_id != goal.id
        or work.context.revision != state.revision
        or work.project != goal.project_id
        or not state.requires_github
        or not state.requires_context
        or not work.context.is_runtime
        or goal.criteria != ["tests_pass"]
        or goal.constraints.deploy is not False
        or set(work.work) != {"patch", "verify"}
        or not work.work["patch"].proof
    ):
        return None
    review = work.work["verify"].proof
    if not review:
        return None
    params = {**work.scope, "actor": goal.actor_id}
    proof = (
        await state.conn.execute(
            text("""
                SELECT * FROM policy.github_proof(:project,:actor,:goal,:revision)
                WHERE valid_until>clock_timestamp()
            """),
            params,
        )
    ).one_or_none()
    # Rebuild the only admissible Git objects from the sealed P07 source.
    commit = build_commit(SOURCE_SHA256, PATCH_BYTES)
    if (
        proof is None
        or proof.source_sha256 != commit.source_sha256
        or proof.commit_sha != commit.commit_sha
        or proof.base_sha != commit.base_sha
        or proof.artifact_sha256 != commit.artifact_sha256
    ):
        return None
    operations: list[GithubOperation] = ["github.publish_branch"]
    if require_pr:
        operations.append("github.create_pull_request")
    receipts: list[_Receipt] = []
    for operation in operations:
        expected = github_action(
            project_id=goal.project_id,
            actor_id=goal.actor_id,
            goal_id=goal.id,
            revision=state.revision,
            operation=operation,
        )
        key = UUID(expected.action_id)
        view = await get_action(
            state.conn, project_id=goal.project_id, actor_id=goal.actor_id, action_id=key
        )
        if view.action != expected or view.outcome != "NEEDS_APPROVAL":
            return None
        digest = expected_receipt(expected)
        if operation == "github.publish_branch" and (
            proof.branch_action_id != key or proof.branch_receipt_digest != digest
        ):
            return None
        row = (
            await state.conn.execute(
                text("""
                    SELECT l.fence,l.approval_id
                    FROM executor.github_receipts r
                    JOIN executor.action_ledger l
                      ON (l.action_id,l.action_hash,l.fence,l.external_ref,l.receipt_digest)
                        =(r.action_id,r.action_hash,r.fence,r.external_ref,r.receipt_digest)
                    JOIN executor.action_attempts t
                      ON (t.action_id,t.attempt_no,t.approval_id,t.fence,t.state)
                        =(l.action_id,l.attempt_no,l.approval_id,l.fence,l.state)
                    JOIN policy.approvals a
                      ON (a.id,a.action_id,a.action_hash)=(l.approval_id,l.action_id,l.action_hash)
                    WHERE r.goal_id=:goal AND r.project_id=:project AND r.actor_id=:actor
                      AND r.revision=:revision AND r.task_id='verify' AND r.operation=:operation
                      AND r.action_id=:action AND r.action_hash=:hash AND r.commit_sha=:commit
                      AND r.receipt_digest=:receipt AND r.external_ref=:external
                      AND r.artifact_id=:artifact AND r.artifact_sha256=:patch
                      AND r.result_id=:result AND r.attempt_id=:attempt
                      AND r.branch_action_id IS NOT DISTINCT FROM CAST(:branch AS uuid)
                      AND l.state='SUCCEEDED' AND l.resource_key=:target
                      AND a.decision='approve' AND a.actor_id=:actor AND a.project_id=:project
                      AND a.actor_scope_id=:scope AND a.policy_version=:policy
                      AND a.created_at<=t.started_at AND t.started_at<a.expires_at
                """),
                {
                    **params,
                    "action": key,
                    "operation": operation,
                    "hash": action_hash(expected),
                    "commit": commit.commit_sha,
                    "receipt": digest,
                    "external": f"github:{key}:{commit.commit_sha}",
                    "artifact": proof.artifact_id,
                    "patch": commit.artifact_sha256,
                    "result": review.id,
                    "attempt": review.attempt_id,
                    "branch": proof.branch_action_id if receipts else None,
                    "target": expected.payload.target_id,
                    "scope": str(goal.actor_id),
                    "policy": view.policy_version,
                },
            )
        ).one_or_none()
        if row is None:
            return None
        receipts.append(_Receipt(expected, row.approval_id, row.fence, digest))
    return PublicationChecks(
        proof.artifact_id, review.id, review.attempt_id, review.digest, tuple(receipts)
    )
