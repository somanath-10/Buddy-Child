"""Immutable owner facts distinct from owner questions, messages and workflow signals."""

import hashlib
import re
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.audit.repository import AuditEvent, append_audit
from buddy.identity.repository import ScopeDenied
from buddy.module_events.postgres import append_signal
from buddy.policy.canonical import Digest, FakePublish, FrozenModel, Ref
from buddy.policy.service import (
    ActionConflict,
    ActionView,
    Version,
    lock_action_for_update,
    owner_receipt,
    refresh_locked_action,
)


class _ExactDecision(FrozenModel):
    schema_version: Annotated[int, Field(ge=2, le=2)]
    # A new, unique owner event ID even when revoking an earlier approval.
    approval_id: UUID
    action_id: UUID
    action_hash: Digest
    project_id: UUID
    actor_scope_id: Ref
    policy_version: Version
    expected_version: Version
    expires_at: AwareDatetime

    @field_validator("expires_at", mode="before")
    @classmethod
    def exact_timestamp(cls, value: object) -> object:
        if isinstance(value, str) and not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
            value,
        ):
            raise ValueError("use a zoned timestamp with at most microsecond precision")
        return datetime.fromisoformat(value) if isinstance(value, str) else value


class ApprovalCommand(_ExactDecision):
    decision: Literal["approve", "decline"]


class RevokeCommand(_ExactDecision):
    decision: Literal["revoke"]


type OwnerCommand = ApprovalCommand | RevokeCommand
type ResultState = Literal["APPROVED", "DENIED", "REVOKED"]
_TRANSITIONS: dict[str, tuple[ResultState, AuditEvent]] = {
    "approve": ("APPROVED", "action_approved"),
    "decline": ("DENIED", "action_declined"),
    "revoke": ("REVOKED", "action_revoked"),
}


class DecisionReceipt(FrozenModel):
    approval_id: UUID
    action_id: UUID
    state: ResultState
    version: Version


# What the Executor ledger showed when the revoke committed, under the same action lock
# that the Executor takes before it starts a send. RESERVED is NOT_STARTED: a reserved
# send rechecks the approval under that lock and cannot start once it is revoked.
type EffectState = Literal["NOT_STARTED", "EXECUTING", "SUCCEEDED", "FAILED", "UNKNOWN"]
_EFFECTS: dict[str, EffectState] = {
    "NOT_STARTED": "NOT_STARTED",
    "RESERVED": "NOT_STARTED",
    "EXECUTING": "EXECUTING",
    "SUCCEEDED": "SUCCEEDED",
    "FAILED_DEFINITE": "FAILED",
    "UNKNOWN": "UNKNOWN",
    "RECONCILING": "UNKNOWN",
    "MANUAL_REVIEW": "UNKNOWN",
}


class RevokeReceipt(DecisionReceipt):
    """A revoke stops every later send. It never stops or undoes one already started."""

    effect_state: EffectState


async def _require_transition(
    conn: AsyncConnection, command: OwnerCommand, view: ActionView
) -> None:
    if (
        view.version != command.expected_version
        or view.action_hash != command.action_hash
        or view.policy_version != command.policy_version
        or view.outcome != "NEEDS_APPROVAL"
        or command.expires_at > view.expires_at
    ):
        raise ActionConflict("stale action binding")
    now: datetime = (await conn.execute(text("SELECT clock_timestamp()"))).scalar_one()
    if command.expires_at <= now:
        raise ActionConflict("past approval deadline")
    if view.state == "NEEDS_APPROVAL" and command.decision in ("approve", "decline"):
        # Git approval is a distinct owner wait for each stage. Without that
        # wait, a queued Executor could outrun the worker's artifact readback.
        if not isinstance(view.action.payload, FakePublish) and not await conn.scalar(
            text("""
                SELECT 1 FROM goals.goals
                WHERE id=:goal AND project_id=:project AND actor_id=:actor
                    AND status='WAITING_OWNER'
            """),
            {
                "goal": UUID(view.action.goal_id),
                "project": command.project_id,
                "actor": UUID(view.action.actor_scope_id),
            },
        ):
            raise ActionConflict("publication is not awaiting this decision")
        return
    if view.state == "APPROVED":
        if command.decision == "revoke":
            return
        # Git retries after a definite no-effect conflict require a new plan
        # revision and action ID. An in-flight send is reconciled, not re-granted.
        if (
            isinstance(view.action.payload, FakePublish)
            and command.decision == "approve"
            and await conn.scalar(
                text("SELECT policy.retry_allowed(:id,:version)"),
                {"id": command.action_id, "version": command.expected_version},
            )
        ):
            return
    raise ActionConflict("closed action or no proven safe retry")


async def record_decision(
    conn: AsyncConnection, *, actor_id: UUID, command: OwnerCommand, key: str, trace_id: UUID
) -> DecisionReceipt | None:
    """One owner CAS, event, signal and audit. None commits expiry/invalidation only.

    An accepted revoke also reports the send's state, read in the same transaction.
    """
    receipt = await _record_decision(
        conn, actor_id=actor_id, command=command, key=key, trace_id=trace_id
    )
    if receipt is None or command.decision != "revoke":
        return receipt
    try:
        effect = await owner_receipt(
            conn, project_id=command.project_id, actor_id=actor_id, action_id=command.action_id
        )
    except (ActionConflict, ScopeDenied):
        # The revoke itself stands. An unreadable receipt is never shown as no effect.
        return RevokeReceipt(**receipt.model_dump(), effect_state="UNKNOWN")
    return RevokeReceipt(**receipt.model_dump(), effect_state=_EFFECTS[effect.state])


async def _record_decision(
    conn: AsyncConnection, *, actor_id: UUID, command: OwnerCommand, key: str, trace_id: UUID
) -> DecisionReceipt | None:
    if type(command) not in (ApprovalCommand, RevokeCommand):
        raise ActionConflict("not an action decision")
    command = type(command).model_validate(command)
    if command.actor_scope_id != str(actor_id):
        raise ScopeDenied
    view, context = await lock_action_for_update(
        conn,
        project_id=command.project_id,
        actor_id=actor_id,
        action_id=command.action_id,
    )
    if command.expected_version >= 10000:
        raise ActionConflict("action version exhausted")
    state, audit = _TRANSITIONS[command.decision]
    receipt = DecisionReceipt(
        approval_id=command.approval_id,
        action_id=command.action_id,
        state=state,
        version=command.expected_version + 1,
    )
    key_hash = hashlib.sha256(key.encode()).hexdigest()
    request_hash = hashlib.sha256(command.model_dump_json().encode()).hexdigest()
    previous = (
        await conn.execute(
            text("""
            SELECT id,request_hash FROM policy.approvals
            WHERE action_id=:id AND actor_id=:actor AND idempotency_hash=:key
        """),
            {"id": command.action_id, "actor": actor_id, "key": key_hash},
        )
    ).one_or_none()
    same_request = (
        previous is not None
        and previous.id == command.approval_id
        and previous.request_hash == request_hash
    )

    def same_decision(current: ActionView) -> bool:
        return (
            same_request
            and current.state == receipt.state
            and current.version == receipt.version
            and current.action_hash == command.action_hash
            and current.policy_version == command.policy_version
        )

    if view.state == "APPROVED":
        # Check the exact scoped immutable receipt before refreshing pending
        # authority. A completed effect is historical, not another grant.
        effect = await owner_receipt(
            conn, project_id=command.project_id, actor_id=actor_id, action_id=command.action_id
        )
        if effect.state == "SUCCEEDED":
            if same_decision(view):
                return receipt
            raise ActionConflict("action already succeeded")

    view = await refresh_locked_action(conn, view, context, invalidate=False)
    if view.state in ("EXPIRED", "INVALIDATED"):
        return None
    if previous is not None:
        if not same_decision(view):
            raise ActionConflict("reused key or superseded approval")
        return receipt

    await _require_transition(conn, command, view)
    if await conn.scalar(
        text("SELECT EXISTS(SELECT 1 FROM owner_decisions.answers WHERE id=:event)"),
        {"event": command.approval_id},
    ):
        raise ActionConflict("question answer is not an approval")
    inserted = await conn.scalar(
        text("""
            INSERT INTO policy.approvals
                (id,action_id,action_hash,actor_id,project_id,actor_scope_id,policy_version,
                 expected_version,decision,expires_at,request_hash,idempotency_hash)
            VALUES (:approval_id,:action_id,:action_hash,:actor_id,:project_id,:actor_scope_id,
                    :policy_version,:expected_version,:decision,:expires_at,:request_hash,:key)
            ON CONFLICT DO NOTHING RETURNING id
        """),
        {
            **command.model_dump(exclude={"schema_version"}),
            "actor_id": actor_id,
            "request_hash": request_hash,
            "key": key_hash,
        },
    )
    if inserted != command.approval_id:
        raise ActionConflict("duplicate decision")
    changed = await conn.scalar(
        text("""
            UPDATE policy.action_proposals SET state=:state, version=version+1
            WHERE id=:id AND version=:version AND state=:old AND action_hash=:hash
              AND policy_version=:policy AND LEAST(expires_at,:expiry)>clock_timestamp()
            RETURNING version
        """),
        {
            "id": command.action_id,
            "state": state,
            "old": view.state,
            "version": view.version,
            "hash": command.action_hash,
            "policy": command.policy_version,
            "expiry": command.expires_at.astimezone(UTC),
        },
    )
    if changed != receipt.version:
        raise ActionConflict("stale approval")
    await append_signal(
        conn,
        goal_id=UUID(view.action.goal_id),
        kind="revoke" if command.decision == "revoke" else "approval",
        subject_ref=command.approval_id,
    )
    await append_audit(
        conn,
        trace_id,
        audit,
        "allowed",
        actor_id=actor_id,
        project_id=command.project_id,
        target_id=command.action_id,
    )
    return receipt
