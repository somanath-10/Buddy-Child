"""Policy-owned proposals. The caller owns a single short operational transaction."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.audit.repository import append_audit
from buddy.identity.repository import ScopeDenied
from buddy.notifier.outbox import enqueue_approval
from buddy.policy.canonical import (
    Action,
    Digest,
    FrozenModel,
    action_hash,
    canonical_bytes,
    expected_receipt,
    parse_action,
)
from buddy.policy.engine import Outcome, PolicyContext, evaluate, load_context

type ActionState = Literal[
    "NEEDS_APPROVAL", "APPROVED", "DENIED", "REVOKED", "EXPIRED", "INVALIDATED", "ALLOWED_INTERNAL"
]
type Version = Annotated[int, Field(ge=1, le=10000)]


class ActionSummary(FrozenModel):
    action_id: UUID
    state: ActionState
    action_hash: Digest
    version: Version
    plan_revision: Annotated[int, Field(ge=1, le=3)]


class ActionPage(FrozenModel):
    items: Annotated[list[ActionSummary], Field(max_length=6)]


async def owner_actions(
    conn: AsyncConnection, *, project_id: UUID, actor_id: UUID, goal_id: UUID
) -> ActionPage:
    rows = await conn.execute(
        text("""
            SELECT id AS action_id, state, action_hash, version, plan_revision
            FROM policy.action_proposals
            WHERE project_id=:project AND actor_id=:actor AND goal_id=:goal
            ORDER BY plan_revision DESC,created_at DESC,id DESC LIMIT 6
        """),
        {"project": project_id, "actor": actor_id, "goal": goal_id},
    )
    return ActionPage(items=[ActionSummary.model_validate(dict(row)) for row in rows.mappings()])


class ActionView(FrozenModel):
    action: Action
    action_hash: Digest
    state: ActionState
    version: Version
    policy_version: Version | None
    expires_at: AwareDatetime
    # Decision on the *proposal*, not a receipt for an external effect.
    outcome: Literal["NEEDS_APPROVAL", "DENY", "ALLOW"]
    reason: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,99}$")]


class ActionConflict(ValueError):
    """An immutable binding or state predicate failed."""


async def get_action(
    conn: AsyncConnection, *, project_id: UUID, actor_id: UUID, action_id: UUID
) -> ActionView:
    row = (
        await conn.execute(
            text("""
                SELECT p.*, d.outcome, d.reason,
                       LEAST(p.expires_at, a.expires_at) AS deadline
                FROM policy.action_proposals p
                JOIN LATERAL (
                    SELECT outcome,reason FROM policy.policy_decisions
                    WHERE action_id=p.id ORDER BY created_at,id LIMIT 1
                ) d ON true
                LEFT JOIN policy.approvals a
                  ON a.action_id=p.id AND a.expected_version=p.version-1 AND a.decision='approve'
                WHERE p.project_id=:project AND p.actor_id=:actor AND p.id=:id
            """),
            {"project": project_id, "actor": actor_id, "id": action_id},
        )
    ).one_or_none()
    if row is None:
        raise ScopeDenied
    try:
        action = parse_action(row.canonical_json)
    except ValueError as error:
        raise ActionConflict("invalid stored action") from error
    if (
        action.action_id != str(row.id)
        or action.goal_id != str(row.goal_id)
        or action.project_id != str(row.project_id)
        or action.actor_scope_id != str(row.actor_id)
        or action.actor_scope_id != row.actor_scope_id
        or action.plan_revision != row.plan_revision
        or action.task_id != row.task_id
        or action.payload.target_id != row.target_id
        or canonical_bytes(action).decode() != row.canonical_json
        or action_hash(action) != row.action_hash
    ):
        raise ActionConflict("immutable proposal mismatch")
    return ActionView(
        action=action,
        action_hash=row.action_hash,
        state=row.state,
        version=row.version,
        policy_version=row.policy_version,
        expires_at=row.deadline,
        outcome=row.outcome,
        reason=row.reason,
    )


class ExecutionReceipt(FrozenModel):
    action_id: UUID
    action_hash: Digest
    state: Literal[
        "NOT_STARTED",
        "RESERVED",
        "EXECUTING",
        "SUCCEEDED",
        "FAILED_DEFINITE",
        "UNKNOWN",
        "RECONCILING",
        "MANUAL_REVIEW",
    ]
    receipt_digest: Digest | None
    attempt_no: Annotated[int, Field(ge=1, le=3)] | None
    updated_at: AwareDatetime | None


async def owner_receipt(
    conn: AsyncConnection,
    *,
    project_id: UUID,
    actor_id: UUID,
    action_id: UUID,
) -> ExecutionReceipt:
    view = await get_action(conn, project_id=project_id, actor_id=actor_id, action_id=action_id)
    row = (
        (
            await conn.execute(
                text("SELECT * FROM executor.owner_receipt(:project,:actor,:action)"),
                {"project": project_id, "actor": actor_id, "action": action_id},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ScopeDenied
    receipt = ExecutionReceipt.model_validate(dict(row))
    expected = expected_receipt(view.action) if receipt.state == "SUCCEEDED" else None
    if (
        receipt.action_id != action_id
        or receipt.action_hash != view.action_hash
        or receipt.receipt_digest != expected
        or (receipt.state == "NOT_STARTED") != (receipt.attempt_no is None)
        or (receipt.state == "NOT_STARTED") != (receipt.updated_at is None)
    ):
        raise ActionConflict("unverified receipt")
    return receipt


async def _lock_target(conn: AsyncConnection, action: Action) -> None:
    # Same target namespace as Executor. No process may hold this across dispatch.
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:target, 5))"),
        {"target": action.payload.target_id},
    )


async def refresh_locked_action(
    conn: AsyncConnection, view: ActionView, context: PolicyContext | None, *, invalidate: bool
) -> ActionView:
    """Refresh pending authority while holding the proposal and scope locks."""
    if view.state not in ("NEEDS_APPROVAL", "APPROVED"):
        return view
    now: datetime = (await conn.execute(text("SELECT clock_timestamp()"))).scalar_one()
    decision = evaluate(view.action, context, policy_version=view.policy_version)
    state: Literal["EXPIRED", "INVALIDATED"]
    if now >= view.expires_at or (
        context and context.evidence_expires_at and now >= context.evidence_expires_at
    ):
        state = "EXPIRED"
    elif (
        invalidate
        or view.outcome != "NEEDS_APPROVAL"
        or view.policy_version is None
        or decision.outcome != Outcome.NEEDS_APPROVAL
    ):
        state = "INVALIDATED"
    else:
        return view
    aid = UUID(view.action.action_id)
    version = await conn.scalar(
        text("""
            UPDATE policy.action_proposals SET state=:state, version=version+1
            WHERE id=:id AND version=:version AND state=:old RETURNING version
        """),
        {"state": state, "id": aid, "version": view.version, "old": view.state},
    )
    if version != view.version + 1:
        raise ActionConflict("concurrent action change")
    await append_audit(
        conn,
        uuid4(),
        "action_expired" if state == "EXPIRED" else "action_invalidated",
        "denied",
        project_id=UUID(view.action.project_id),
        target_id=aid,
    )
    return view.model_copy(update={"state": state, "version": version})


async def lock_action_for_update(
    conn: AsyncConnection, *, project_id: UUID, actor_id: UUID, action_id: UUID
) -> tuple[ActionView, PolicyContext | None]:
    # The initial scoped lookup only locates immutable lock keys. Read mutable
    # state again after acquiring scope, target, proposal and approval locks.
    first = await get_action(conn, project_id=project_id, actor_id=actor_id, action_id=action_id)
    context = await load_context(conn, first.action)
    await _lock_target(conn, first.action)
    if not await conn.scalar(text("SELECT policy.lock_action(:id)"), {"id": action_id}):
        raise ActionConflict("missing proposal")
    view = await get_action(conn, project_id=project_id, actor_id=actor_id, action_id=action_id)
    return view, context if first.action == view.action else None


async def refresh_action(
    conn: AsyncConnection,
    *,
    project_id: UUID,
    actor_id: UUID,
    action_id: UUID,
    cancel: bool = False,
) -> ActionView:
    view, context = await lock_action_for_update(
        conn, project_id=project_id, actor_id=actor_id, action_id=action_id
    )
    return await refresh_locked_action(conn, view, context, invalidate=cancel)


async def propose(conn: AsyncConnection, *, action: Action, ttl_seconds: int = 3600) -> ActionView:
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 86400:
        raise ActionConflict("invalid proposal lifetime")
    action = parse_action(action)
    project, actor = UUID(action.project_id), UUID(action.actor_scope_id)
    aid, goal = UUID(action.action_id), UUID(action.goal_id)
    context = await load_context(conn, action)
    await _lock_target(conn, action)
    if await conn.scalar(text("SELECT policy.lock_action(:id)"), {"id": aid}):
        view = await get_action(conn, project_id=project, actor_id=actor, action_id=aid)
        # A replay cannot extend the deadline or replace a payload. An attempted
        # change under the same trusted ID invalidates any pending authority.
        return await refresh_locked_action(conn, view, context, invalidate=view.action != action)

    decision = evaluate(action, context)
    version = context.policy_version if context is not None else None
    state = {
        Outcome.DENY: "DENIED",
        Outcome.ALLOW: "ALLOWED_INTERNAL",
        Outcome.NEEDS_APPROVAL: "NEEDS_APPROVAL",
    }[decision.outcome]
    now: datetime = (await conn.execute(text("SELECT clock_timestamp()"))).scalar_one()
    expires = now.astimezone(UTC) + timedelta(seconds=ttl_seconds)
    if context and context.github_operation and context.evidence_expires_at:
        expires = min(expires, context.evidence_expires_at)
        if expires <= now:
            raise ActionConflict("publication evidence expired")
    await conn.execute(
        text("""
            INSERT INTO policy.action_proposals
                (id,project_id,goal_id,actor_id,actor_scope_id,plan_revision,task_id,target_id,
                 action_hash,canonical_json,policy_version,state,expires_at)
            VALUES (:id,:project,:goal,:actor,:scope,:revision,:task,:target,
                    :hash,:canonical,:policy,:state,:expires)
        """),
        {
            "id": aid,
            "project": project,
            "goal": goal,
            "actor": actor,
            "scope": action.actor_scope_id,
            "revision": action.plan_revision,
            "task": action.task_id,
            "target": action.payload.target_id,
            "hash": action_hash(action),
            "canonical": canonical_bytes(action).decode(),
            "policy": version,
            "state": state,
            "expires": expires,
        },
    )
    await conn.execute(
        text("""
            INSERT INTO policy.policy_decisions(action_id,outcome,reason,policy_version)
            VALUES (:id,:outcome,:reason,:policy)
        """),
        {
            "id": aid,
            "outcome": decision.outcome.value,
            "reason": decision.reason,
            "policy": version,
        },
    )
    trace = uuid4()
    await append_audit(conn, trace, "action_proposed", "allowed", project_id=project, target_id=aid)
    await append_audit(
        conn,
        trace,
        "policy_decision",
        "denied" if decision.outcome == Outcome.DENY else "allowed",
        project_id=project,
        target_id=aid,
    )
    if decision.outcome == Outcome.NEEDS_APPROVAL:
        await enqueue_approval(conn, project_id=project, goal_id=goal, action_id=aid)
    return await get_action(conn, project_id=project, actor_id=actor, action_id=aid)
