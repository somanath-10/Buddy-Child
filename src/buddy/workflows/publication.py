"""An optional, trusted post-verification fixture. No provider or Executor access."""

from hashlib import sha256
from typing import Literal
from uuid import UUID

from sqlalchemy import text

from buddy.goals.workflow import GoalState
from buddy.plans.validation import PlanRejected
from buddy.policy.canonical import Action, FakePublish, action_hash
from buddy.policy.engine import fixture_action_id, resolve_fixture_target
from buddy.policy.service import ActionView, get_action, propose, refresh_action
from buddy.tasks.execution import Execution
from buddy.workflows.contracts import ActionRef


async def _expected(state: GoalState, work: Execution) -> Action | None:
    """Reconstruct every effect-bearing field from the current scoped proof chain."""
    review = work.work.get("verify")
    if (
        not review
        or not review.proof
        or not review.task.required
        or review.task.capability_id != "reviewer.verify"
        or not any(c.predicate_id == "artifact_hash_verified" for c in review.task.success_criteria)
        or any(item.task.required and not item.proof for item in work.work.values())
    ):
        return None
    g = state.goal
    scope = await state.conn.scalar(
        text("SELECT scope_key FROM identity.projects WHERE id=:project AND active"),
        {"project": g.project_id},
    )
    target = resolve_fixture_target(scope, g.target)
    if not target:
        raise PlanRejected("PLAN_SCOPE_UNAVAILABLE")
    return Action(
        schema_version=2,
        action_id=str(fixture_action_id(g.id, state.revision)),
        goal_id=str(g.id),
        task_id=review.task.task_id,
        plan_revision=state.revision,
        project_id=str(g.project_id),
        actor_scope_id=str(g.actor_id),
        payload=FakePublish(
            operation="fake_publish", target_id=target, artifact_sha256=review.proof.digest
        ),
    )


async def _existing(state: GoalState) -> UUID | None:
    """No parallel proposal and no prior unclosed or externally executed revision."""
    rows = await state.conn.execute(
        text("""
            SELECT p.id,p.plan_revision,p.state,l.state AS ledger_state
            FROM policy.action_proposals p
            LEFT JOIN executor.action_ledger l ON l.action_id=p.id
            WHERE p.goal_id=:goal
        """),
        {"goal": state.goal.id},
    )
    current = None
    for row in rows:
        if row.id != fixture_action_id(state.goal.id, row.plan_revision):
            raise PlanRejected("ACTION_BINDING_MISMATCH")
        if row.plan_revision == state.revision:
            current = row.id
        elif (
            row.plan_revision > state.revision
            or row.state not in {"INVALIDATED", "EXPIRED", "DENIED", "REVOKED"}
            or row.ledger_state is not None
        ):
            raise PlanRejected("STALE_ACTION_BINDING")
    return current


async def _invalidate(state: GoalState, key: UUID) -> None:
    await refresh_action(
        state.conn,
        project_id=state.goal.project_id,
        actor_id=state.goal.actor_id,
        action_id=key,
        cancel=True,
    )


async def invalidate_before_replan(state: GoalState) -> bool:
    if not state.requires_publish or not (key := await _existing(state)):
        return False
    if await state.conn.scalar(
        text("SELECT 1 FROM executor.action_ledger WHERE action_id=:key"), {"key": key}
    ):
        raise PlanRejected("ACTION_ALREADY_CLAIMED")
    await _invalidate(state, key)
    return True


async def proposal(state: GoalState, work: Execution, ttl: int) -> ActionView | None:
    if not state.requires_publish:
        return None
    key = await _existing(state)
    expected = await _expected(state, work)
    if not expected:
        if key:
            return await refresh_action(
                state.conn,
                project_id=state.goal.project_id,
                actor_id=state.goal.actor_id,
                action_id=key,
                cancel=True,
            )
        return None
    # Policy's idempotent proposal refreshes a stored decision under scope,
    # target and approval locks. Retry cannot renew its deadline or authority.
    view = await propose(state.conn, action=expected, ttl_seconds=ttl)
    if view.state in {"APPROVED", "NEEDS_APPROVAL"} and view.action != expected:
        raise PlanRejected("ACTION_BINDING_MISMATCH")
    return view


async def needs_approval(state: GoalState, view: ActionView) -> bool:
    if view.state == "NEEDS_APPROVAL":
        return True
    if view.state != "APPROVED":
        return False
    # APPROVED can describe a consumed grant. Wait for a new owner event
    # only on a fenced, retryable no-effect proof and remaining policy budget.
    # Contextual retry authorization itself also requires WAITING_OWNER; read
    # eligibility first so the supervisor, not the approval caller, reopens it.
    eligibility = (
        text("SELECT policy.can_reopen_retry(:action,:version)")
        if state.requires_context
        else text("SELECT policy.retry_allowed(:action,:version)")
    )
    return bool(
        await state.conn.scalar(
            eligibility,
            {"action": UUID(view.action.action_id), "version": view.version},
        )
    )


async def record_pending(state: GoalState, ref: ActionRef) -> None:
    """A delayed Activity must never freeze a different revision or a new grant."""
    if (
        not (state.requires_publish or state.requires_github)
        or state.revision != ref.revision
        or state.goal.status not in {"RUNNING", "CANCEL_REQUESTED"}
    ):
        return
    key = UUID(ref.action_id) if state.requires_github else await _existing(state)
    if not key or str(key) != ref.action_id:
        raise PlanRejected("STALE_ACTION_BINDING")
    pending = await state.conn.scalar(
        text("""
            SELECT 1 FROM executor.action_ledger l
            JOIN policy.approvals a
              ON (a.id,a.action_id,a.action_hash)=(l.approval_id,l.action_id,l.action_hash)
            JOIN policy.action_proposals p ON p.id=l.action_id AND p.action_hash=l.action_hash
            WHERE p.id=:key AND p.goal_id=:goal AND p.plan_revision=:revision
              AND a.expected_version + 1=:version AND a.decision='approve'
              AND l.state IN ('RESERVED','EXECUTING','UNKNOWN','RECONCILING','MANUAL_REVIEW')
        """),
        {
            "key": key,
            "goal": state.goal.id,
            "revision": ref.revision,
            "version": ref.action_version,
        },
    )
    if pending:
        await state.move("UNCERTAIN")


type Effect = Literal["SATISFIED", "UNMET", "REVIEW", "VERIFIED_PARTIAL", "PROVED_ABSENT"]


async def verify_outcome(
    state: GoalState, work: Execution, *, verifying: bool, recheck: bool = False
) -> Effect:
    """The Activity response cannot assert a write. Verify the fenced SQL receipt."""
    if not state.requires_publish:
        return "SATISFIED"
    key = await _existing(state)
    if not key:
        return "REVIEW" if verifying else "UNMET"
    row = (
        await state.conn.execute(
            text("""
                SELECT l.state,l.action_hash,l.resource_key,l.external_ref,l.receipt_digest,
                       a.id AS approval_id, a.expected_version, a.policy_version,
                       t.state AS attempt_state
                FROM executor.action_ledger l
                LEFT JOIN executor.action_attempts t
                  ON (t.action_id,t.attempt_no,t.approval_id,t.fence)
                    =(l.action_id,l.attempt_no,l.approval_id,l.fence)
                LEFT JOIN policy.approvals a
                  ON a.id=l.approval_id AND a.action_id=l.action_id
                     AND a.action_hash=l.action_hash AND a.decision='approve'
                     AND a.actor_id=:actor AND a.project_id=:project AND a.actor_scope_id=:scope
                     AND a.created_at<=t.started_at AND t.started_at<a.expires_at
                WHERE l.action_id=:key
            """),
            {
                "key": key,
                "actor": state.goal.actor_id,
                "project": state.goal.project_id,
                "scope": str(state.goal.actor_id),
            },
        )
    ).one_or_none()
    if row and (not row.approval_id or row.state != row.attempt_state):
        return "REVIEW"
    if not row or (row.state == "FAILED_DEFINITE" and not recheck):
        # Fence any still-open grant, including a queued but never-started
        # dispatch. An apparent success with no durable receipt is uncertain.
        await _invalidate(state, key)
        return "REVIEW" if verifying else "UNMET"
    if row.state not in {"SUCCEEDED", "FAILED_DEFINITE"}:
        # Includes RESERVED, EXECUTING, UNKNOWN, RECONCILING and MANUAL_REVIEW.
        return "REVIEW"
    view = await get_action(
        state.conn, project_id=state.goal.project_id, actor_id=state.goal.actor_id, action_id=key
    )
    expected = await _expected(state, work)
    if (
        not expected
        or expected != view.action
        or view.outcome != "NEEDS_APPROVAL"
        or row.policy_version != view.policy_version
        or row.action_hash != action_hash(expected)
        or row.resource_key != expected.payload.target_id
    ):
        return "REVIEW"
    if row.state == "FAILED_DEFINITE":
        if row.external_ref is not None or row.receipt_digest is not None:
            return "REVIEW"
        return "PROVED_ABSENT"
    if row.external_ref != f"fake_publish:{key}":
        return "REVIEW"
    # Independent verifier of the closed fixture marker. The worker never
    # imports provider code, receives a credential or reads the fixture store.
    marker = f"fake_publish:v1\0{key}\0{row.resource_key}\0{row.action_hash}"
    if row.receipt_digest != sha256(marker.encode()).hexdigest():
        return "REVIEW"
    if view.state in {"REVOKED", "INVALIDATED", "EXPIRED"}:
        return "VERIFIED_PARTIAL"
    if view.state != "APPROVED" or row.expected_version + 1 != view.version:
        return "REVIEW"
    return "SATISFIED"
