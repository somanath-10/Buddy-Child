"""Only immutable action IDs cross this boundary. No caller-selected target or operation."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from temporalio import activity

from buddy.audit.repository import append_audit
from buddy.identity.repository import ScopeDenied
from buddy.policy.canonical import Action, parse_action
from buddy.policy.engine import Outcome, PolicyContext, evaluate, load_context
from buddy.policy.service import ActionView, get_action
from buddy.workflows.contracts import WORKFLOW_NAME
from buddy.workflows.signals import canonical_id
from executor import ledger, reconcile, resource_claims
from executor.ledger import Claim, Entry
from executor.ports import GitWritePort, PublishPort


@dataclass(frozen=True, slots=True)
class Snapshot:
    view: ActionView
    context: PolicyContext | None
    entry: Entry | None

    @property
    def github(self) -> Action | None:
        action = self.view.action
        return action if action.payload.operation != "fake_publish" else None

    async def approval(self, conn: AsyncConnection, attempt_no: int) -> UUID | None:
        action = self.view.action
        if (
            self.view.state != "APPROVED"
            or self.view.outcome != "NEEDS_APPROVAL"
            or self.view.policy_version is None
            or self.context is None
            or self.context.evidence_expires_at is None
            or attempt_no > self.context.max_attempts
            or evaluate(action, self.context, policy_version=self.view.policy_version).outcome
            is not Outcome.NEEDS_APPROVAL
        ):
            return None
        approval: UUID | None = await conn.scalar(
            text("""
            SELECT a.id FROM policy.approvals a
            JOIN policy.action_proposals p ON p.id=a.action_id
            JOIN goals.goals g ON g.id=p.goal_id
            WHERE p.id=:action AND g.status='RUNNING' AND p.state='APPROVED'
              AND a.expected_version=p.version-1 AND a.decision='approve'
              AND a.action_hash=p.action_hash AND a.actor_scope_id=p.actor_scope_id
              AND a.project_id=p.project_id AND a.actor_id=p.actor_id
              AND a.policy_version=p.policy_version AND a.expires_at>clock_timestamp()
              AND p.expires_at>clock_timestamp() AND :evidence_deadline>clock_timestamp()
            """),
            {
                "action": UUID(action.action_id),
                "evidence_deadline": self.context.evidence_expires_at,
            },
        )
        return approval


async def snapshot_action(conn: AsyncConnection, action_id: UUID) -> Snapshot | None:
    # An in-process service call still requires the separate executor SQL identity.
    if await conn.scalar(text("SELECT current_user")) != "buddy_executor_service":
        return None
    raw = await conn.scalar(
        text("SELECT canonical_json FROM policy.action_proposals WHERE id=:id"),
        {"id": action_id},
    )
    try:
        action = parse_action(raw)
        if str(action_id) != action.action_id:
            return None
        project, actor, goal = map(UUID, (action.project_id, action.actor_scope_id, action.goal_id))
    except ValueError:
        return None
    if activity.in_activity():
        info = activity.info()
        if (
            info.workflow_type != WORKFLOW_NAME
            or info.workflow_id != f"goal:{goal}"
            or not info.workflow_run_id
            or not canonical_id(info.workflow_run_id)
            or info.workflow_run_id
            != await conn.scalar(text("SELECT goals.workflow_run(:goal)"), {"goal": goal})
        ):
            return None

    # The first read selected lock keys only. Scope, target, action/approval,
    # then ledger is the shared ordering. Re-read bindings after taking locks.
    context = await load_context(conn, action)
    await resource_claims.lock_target(conn, action.payload.target_id)
    if not await conn.scalar(text("SELECT policy.lock_action(:id)"), {"id": action_id}):
        return None
    try:
        view = await get_action(conn, project_id=project, actor_id=actor, action_id=action_id)
    except (ScopeDenied, ValueError):
        return None
    if view.action != action:
        return None
    entry = await ledger.locked(
        conn,
        action_id,
        view.action_hash,
        action.payload.target_id,
        github=action if action.payload.operation != "fake_publish" else None,
    )
    return Snapshot(view, context, entry)


class Executor:
    """Internal service owned by the dedicated, fake-only Activity worker."""

    def __init__(
        self, engine: AsyncEngine, provider: PublishPort, *, github: GitWritePort | None = None
    ):
        self.engine = engine
        self.provider = provider
        self.github = github

    async def _claim(self, action_id: UUID, *, read_only: bool) -> Claim | str:
        async with self.engine.begin() as conn:
            snapshot = await snapshot_action(conn, action_id)
            if not snapshot:
                return "DENIED"
            attempt_no = 1
            entry = snapshot.entry
            if entry:
                state = await ledger.recover(conn, entry)
                if read_only and state == "UNKNOWN":
                    if snapshot.github is not None and self.github is None:
                        return "UNKNOWN"  # No reader on this worker; preserve the read budget.
                    # A switch, revocation or cancellation prevents sends but
                    # cannot erase the need to account for an in-flight effect.
                    return await reconcile.start_read(conn, entry.claim)
                if (
                    read_only
                    or state != "FAILED_DEFINITE"
                    or not entry.retryable
                    or snapshot.github is not None
                ):
                    if state == "SUCCEEDED" and snapshot.context is None:
                        return "DENIED"
                    return state
                attempt_no = entry.claim.attempt_no + 1
            if read_only or (snapshot.github is not None and self.github is None):
                await append_audit(conn, uuid4(), "policy_decision", "denied", target_id=action_id)
                return "DENIED"
            approval = await snapshot.approval(conn, attempt_no)
            if not approval or (entry and approval == entry.claim.approval_id):
                await append_audit(conn, uuid4(), "policy_decision", "denied", target_id=action_id)
                return "FAILED_DEFINITE" if entry else "DENIED"
            claim = await ledger.reserve(
                conn,
                action_id,
                snapshot.view.action_hash,
                snapshot.view.action.payload.target_id,
                approval,
                attempt_no,
                github=snapshot.github,
            )
            return claim or "BUSY"

    async def _begin_send(self, claim: Claim) -> str:
        async with self.engine.begin() as conn:
            snapshot = await snapshot_action(conn, claim.action_id)
            if not snapshot or not snapshot.entry or snapshot.entry.claim != claim:
                return "UNKNOWN"
            state = await ledger.recover(conn, snapshot.entry)
            if state == "EXECUTING":
                return "UNKNOWN"
            if state != "RESERVED":
                return state
            # No dispatch has occurred yet. Only this path has proof a local
            # preflight refusal is definite. Never infer it from elapsed time.
            approved = await snapshot.approval(conn, claim.attempt_no)
            enabled = claim.github is None or self.github is not None
            state = "EXECUTING" if enabled and approved == claim.approval_id else "FAILED_DEFINITE"
            if not await ledger.move(conn, claim, "RESERVED", state):
                return "UNKNOWN"
            return state

    async def execute(self, action_id: str) -> str:
        if not canonical_id(action_id):
            return "DENIED"
        claim = await self._claim(UUID(action_id), read_only=False)
        if isinstance(claim, str):
            return claim
        state = await self._begin_send(claim)
        if state != "EXECUTING":
            return state
        # Revocation after this commit may race the call. Its result must still
        # be recorded, not relabelled as a cancellation or automatically undone.
        return await reconcile.observe(
            self.engine, self.provider, claim, read_only=False, github=self.github
        )

    async def reconcile(self, action_id: str) -> str:
        if not canonical_id(action_id):
            return "DENIED"
        reader = await self._claim(UUID(action_id), read_only=True)
        if isinstance(reader, str):
            return reader
        return await reconcile.observe(
            self.engine, self.provider, reader, read_only=True, github=self.github
        )
