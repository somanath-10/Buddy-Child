"""Short, scoped goal transactions for the sole workflow supervisor."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import exc as sqlalchemy_exc
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from temporalio import activity
from temporalio.exceptions import ApplicationError

from buddy.audit.repository import append_audit
from buddy.context.service import PlanningContext, planning_context
from buddy.conversation.service import fixture_targets, require_owner
from buddy.goals.fixture_policy import FIXTURE_CRITERIA, fixture_goal_error
from buddy.goals.schemas import Goal, GoalPlan
from buddy.identity.repository import ScopeDenied
from buddy.memory.repository import MemoryConflict
from buddy.owner_decisions.repository import DecisionConflict
from buddy.plans.repository import PlanRepository
from buddy.plans.validation import PlanContext, PlanRejected, ValidatedPlan, validate_plan
from buddy.policy.service import ActionConflict
from buddy.tasks.execution import Execution
from buddy.workflows.contracts import WORKFLOW_NAME
from buddy.workflows.signals import canonical_id
from common.actor import Actor

TERMINAL = {"COMPLETED", "CANCELLED", "PARTIAL", "FAILED", "REQUIRES_REVIEW"}
TRANSITIONS = {
    "COMMITTED": {"PLANNING", "CANCEL_REQUESTED"},
    "PLANNING": {"RUNNING", "CANCEL_REQUESTED", "FAILED", "UNCERTAIN"},
    "RUNNING": {"WAITING_OWNER", "VERIFYING", "PLANNING", "CANCEL_REQUESTED", "UNCERTAIN"},
    "WAITING_OWNER": {"RUNNING", "FAILED", "PARTIAL", "PLANNING", "CANCEL_REQUESTED", "UNCERTAIN"},
    "VERIFYING": {
        "PLANNING",
        "WAITING_OWNER",
        "COMPLETED",
        "FAILED",
        "PARTIAL",
        "CANCEL_REQUESTED",
        "UNCERTAIN",
    },
    "CANCEL_REQUESTED": {"CANCELLED", "PARTIAL", "UNCERTAIN"},
    "UNCERTAIN": {"VERIFYING", "CANCEL_REQUESTED", "REQUIRES_REVIEW"},
}


@dataclass(slots=True)
class GoalState:
    conn: AsyncConnection
    goal: Goal
    latest: GoalPlan | None
    requires_publish: bool = False
    backend_mode: str | None = None
    requires_github: bool = False
    planning_db_as_of: datetime | None = None

    async def pin_github(self) -> None:
        """Only a sealed, opted-in runtime with a durable private context can publish."""
        if (
            self.goal.status != "COMMITTED"
            or self.goal.criteria != ["tests_pass"]
            or self.requires_publish
            or self.backend_mode != "managed_key"
        ):
            raise PlanRejected("GITHUB_FIXTURE_DISABLED")
        await self.conn.execute(
            text("INSERT INTO goals.github_publish_requirements(goal_id) VALUES (:goal)"),
            {"goal": self.goal.id},
        )
        self.requires_github = True

    @property
    def requires_context(self) -> bool:
        return self.backend_mode is not None

    async def pin_context(self, backend_mode: str) -> None:
        """Worker composition selects private storage and scoped context as one requirement."""
        if self.goal.status != "COMMITTED":
            raise PlanRejected("STALE_GOAL")
        await self.conn.execute(
            text(
                "INSERT INTO goals.context_requirements(goal_id,backend_mode) VALUES (:goal,:mode)"
            ),
            {"goal": self.goal.id, "mode": backend_mode},
        )
        self.backend_mode = backend_mode

    async def provenance(self) -> PlanningContext | None:
        if not self.requires_context:
            return None
        g = self.goal
        try:
            return await planning_context(
                self.conn,
                g.actor_id,
                g.project_id,
                f"{g.intent} {g.target}",
                {
                    "intent": g.intent,
                    "target": g.target,
                    "criteria": g.criteria,
                    "deploy": g.constraints.deploy,
                },
            )
        except MemoryConflict:
            raise PlanRejected("CONTEXT_UNAVAILABLE") from None

    async def pin_publication(self) -> None:
        # Durable before invoking the planner. A restarted worker never changes
        # a goal's requirements based on a different process environment.
        if self.goal.status != "COMMITTED":
            raise PlanRejected("STALE_GOAL")
        await self.conn.execute(
            text("INSERT INTO goals.fixture_publish_requirements(goal_id) VALUES (:goal)"),
            {"goal": self.goal.id},
        )
        self.requires_publish = True

    @property
    def revision(self) -> int:
        return self.latest.revision if self.latest else 0

    @property
    def cancelled(self) -> bool:
        return self.goal.status in {"CANCEL_REQUESTED", "CANCELLED"}

    async def move(self, status: str) -> None:
        g = self.goal
        if status not in TRANSITIONS.get(g.status, set()):
            raise PlanRejected("INVALID_GOAL_TRANSITION")
        changed = await self.conn.scalar(
            text("""
            UPDATE goals.goals SET status=:next, version=version+1
            WHERE id=:goal AND project_id=:project AND status=:prior AND version=:version
            RETURNING version
        """),
            {
                "goal": g.id,
                "project": g.project_id,
                "prior": g.status,
                "version": g.version,
                "next": status,
            },
        )
        if not changed:
            raise PlanRejected("STALE_GOAL")
        self.goal = g.model_copy(update={"status": status, "version": changed})
        await append_audit(
            self.conn,
            uuid4(),
            "goal_state_changed",
            "allowed",
            project_id=g.project_id,
            target_id=g.id,
        )

    async def resolve_uncertainty(self) -> None:
        """Only after an independent fenced receipt or definite no-effect check."""
        if not (self.requires_publish or self.requires_github) or self.goal.status != "UNCERTAIN":
            raise PlanRejected("NOT_UNCERTAIN")
        # The owner might have cancelled before the uncertainty was observed.
        # The command and goal change share a transaction. No relay ACK is needed.
        cancel = await self.conn.scalar(
            text("SELECT goals.cancel_requested(:goal)"), {"goal": self.goal.id}
        )
        if not isinstance(cancel, bool):
            raise PlanRejected("CANCELLATION_UNCONFIRMED")
        await self.move("CANCEL_REQUESTED" if cancel else "VERIFYING")

    async def context(self, revision: int) -> PlanContext:
        g = self.goal
        await require_owner(self.conn, Actor(g.actor_id), g.project_id)
        if (
            g.constraints.deploy is not False
            or fixture_goal_error(
                g.intent,
                g.target,
                g.criteria,
                targets=await fixture_targets(self.conn, g.project_id),
                allow_isolated_goals=True,
            )
            is not None
        ):
            raise PlanRejected("PLAN_SCOPE_UNAVAILABLE")
        criteria = tuple(dict.fromkeys(p for c in g.criteria for p in FIXTURE_CRITERIA[c]))
        return PlanContext(g.id, revision, f"fixture:{g.project_id}", criteria)

    async def execution(self, revision: int, *, status: str = "ACTIVE") -> Execution:
        plan = self.latest
        if not plan or plan.revision != revision or plan.status != status:
            raise PlanRejected("STALE_REVISION")
        context = await self.context(revision)
        if self.requires_context and status == "ACTIVE":
            snapshot = await self.provenance()
            if snapshot is None:
                raise PlanRejected("CONTEXT_UNAVAILABLE")
            await PlanRepository(self.conn).bind_context(
                self.goal.project_id,
                self.goal.id,
                revision,
                self.goal.actor_id,
                plan.plan_hash,
                snapshot,
            )
        validated = validate_plan(plan.payload.model_dump(mode="json"), context, stored=True)
        if validated.plan_hash != plan.plan_hash:
            raise PlanRejected("PLAN_HASH_MISMATCH")
        work = Execution(self.conn, self.goal.project_id, context, self.goal.draft_digest)
        await work.load(validated)
        return work

    async def change_plan(self, prior: str, status: str) -> None:
        if not self.latest:
            raise PlanRejected("STALE_REVISION")
        updated = await self.conn.scalar(
            text("""
            UPDATE plans.plan_revisions SET status=:status
            WHERE project_id=:project AND goal_id=:goal AND revision=:revision AND status=:prior
            RETURNING revision
        """),
            {
                "status": status,
                "prior": prior,
                "revision": self.revision,
                "project": self.goal.project_id,
                "goal": self.goal.id,
            },
        )
        if not updated:
            raise PlanRejected("STALE_REVISION")
        self.latest = self.latest.model_copy(update={"status": status})

    async def publish(
        self, plan: ValidatedPlan, provenance: PlanningContext | None = None
    ) -> Execution:
        g = self.goal
        if provenance != await self.provenance():
            raise PlanRejected("STALE_PLANNING_CONTEXT")
        # No implicit evidence reuse across context versions. Re-run both
        # fixture tasks until explicit re-linking across revisions is supported.
        previous = (
            await self.execution(self.revision, status="SUPERSEDED")
            if self.latest and not self.requires_context
            else None
        )
        repo = PlanRepository(self.conn)
        await repo.append(g.project_id, g.id, plan)
        self.latest = GoalPlan.model_validate(await repo.latest(g.project_id, g.id))
        if provenance is not None:
            await repo.bind_context(
                g.project_id,
                g.id,
                self.revision,
                g.actor_id,
                plan.plan_hash,
                provenance,
                publish=True,
            )
        await self.change_plan("VALIDATED", "ACTIVE")
        await append_audit(
            self.conn,
            uuid4(),
            "goal_plan_validated",
            "allowed",
            project_id=g.project_id,
            target_id=g.id,
        )
        work = await self.execution(self.revision)
        if previous:
            await work.reuse(previous)
        await self.move("RUNNING")
        return work


@asynccontextmanager
async def locked_goal(engine: AsyncEngine, goal_id: str) -> AsyncIterator[GoalState]:
    if not canonical_id(goal_id):
        raise ApplicationError("INVALID_GOAL_ID", type="INVALID", non_retryable=True)
    execution = activity.info() if activity.in_activity() else None
    if execution is not None and (
        execution.workflow_id != f"goal:{goal_id}"
        or execution.workflow_type != WORKFLOW_NAME
        or execution.workflow_run_id is None
        or not canonical_id(execution.workflow_run_id)
    ):
        raise ApplicationError("START_CONFLICT", type="START_CONFLICT", non_retryable=True)
    try:
        async with engine.begin() as conn:
            if execution is not None:
                # A workflow task may wake before the relay ACK, including after a
                # process crash. Never claim admission in place of that relay.
                bound = await conn.scalar(
                    text("SELECT goals.workflow_run(:goal)"), {"goal": UUID(goal_id)}
                )
                if bound is None:
                    raise ApplicationError("START_NOT_CONFIRMED", type="START_NOT_CONFIRMED")
                if bound != execution.workflow_run_id:
                    raise ApplicationError(
                        "START_CONFLICT", type="START_CONFLICT", non_retryable=True
                    )
            # The archived P04 schema has no protected operation. For opted-in
            # goals take the same scope/settings/goal locks as Policy/Executor,
            # before plan or task locks. Revoked scope may still need quarantine.
            has_publication = await conn.scalar(
                text(
                    "SELECT to_regnamespace('policy') IS NOT NULL OR to_regclass('goals.fixture_publish_requirements') IS NOT NULL"
                )
            )
            scope_locked = False
            if has_publication:
                scope_locked = (
                    await conn.execute(
                        text("""
                        SELECT policy.lock_scope(g.project_id,g.actor_id,g.id)
                        FROM goals.goals g JOIN goals.fixture_publish_requirements f ON f.goal_id=g.id
                        WHERE g.id=:goal
                    """),
                        {"goal": UUID(goal_id)},
                    )
                ).first() is not None
            has_github = await conn.scalar(
                text("SELECT to_regclass('goals.github_publish_requirements') IS NOT NULL")
            )
            if has_github:
                github_locked = (
                    await conn.execute(
                        text("""
                        SELECT policy.lock_scope(g.project_id,g.actor_id,g.id)
                        FROM goals.goals g JOIN goals.github_publish_requirements f ON f.goal_id=g.id
                        WHERE g.id=:goal
                    """),
                        {"goal": UUID(goal_id)},
                    )
                ).first() is not None
                scope_locked = scope_locked or github_locked
            # Non-SDK calls exist only in isolated repository/Activity tests.
            row = (
                (
                    await conn.execute(
                        text("""
                SELECT id,project_id,actor_id,draft_id,draft_version,draft_digest,
                       source_suggestion_id,source_ref,intent,target,criteria,constraints,
                       status,version,created_at,statement_timestamp() AS planning_db_as_of
                FROM goals.goals WHERE id=:id FOR NO KEY UPDATE
            """),
                        {"id": UUID(goal_id)},
                    )
                )
                .mappings()
                .one_or_none()
            )
            if not row:
                raise PlanRejected("GOAL_NOT_FOUND")
            goal_fields = dict(row)
            planning_db_as_of = goal_fields.pop("planning_db_as_of", None)
            g = Goal.model_validate(goal_fields)
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:scope,0))"),
                {"scope": f"plan:{g.project_id}:{g.id}"},
            )
            prior = await PlanRepository(conn).latest(g.project_id, g.id)
            # The first load may have committed the opt-in while we waited.
            pinned = has_publication and await conn.scalar(
                text("SELECT 1 FROM goals.fixture_publish_requirements WHERE goal_id=:goal"),
                {"goal": g.id},
            )
            # The P04–06 archived schemas have no context requirements.
            backend_mode = None
            if await conn.scalar(
                text("SELECT to_regclass('goals.context_requirements') IS NOT NULL")
            ):
                backend_mode = await conn.scalar(
                    text("SELECT backend_mode FROM goals.context_requirements WHERE goal_id=:goal"),
                    {"goal": g.id},
                )
            github = has_github and await conn.scalar(
                text("SELECT 1 FROM goals.github_publish_requirements WHERE goal_id=:goal"),
                {"goal": g.id},
            )
            if (pinned or github) and not scope_locked:
                # The opt-in committed while this transaction waited for the
                # goal lock, after the scope lock was skipped. Never continue
                # out of lock order; a retry takes the scope lock first.
                raise ApplicationError("GOAL_SCOPE_LOCK_RETRY", type="TRANSIENT")
            yield GoalState(
                conn,
                g,
                GoalPlan.model_validate(prior) if prior else None,
                bool(pinned),
                backend_mode,
                bool(github),
                planning_db_as_of if isinstance(planning_db_as_of, datetime) else None,
            )
    except PlanRejected as error:
        kind = "STALE_FENCE" if error.code.startswith("STALE_") else "INVALID"
        raise ApplicationError(error.code, type=kind, non_retryable=True) from None
    except ScopeDenied:
        raise ApplicationError("SCOPE_DENIED", type="DENIED", non_retryable=True) from None
    except (DecisionConflict, ActionConflict, ValidationError):
        raise ApplicationError("INVALID_STATE", type="INVALID", non_retryable=True) from None
    except SQLAlchemyError as error:
        raise storage_failure(error) from None


def storage_failure(error: SQLAlchemyError) -> ApplicationError:
    """Classify a storage error. Never copy SQL parameters or connection details."""
    state = getattr(getattr(error, "orig", None), "sqlstate", None)
    if state:
        retry = state.startswith(("08", "40", "53", "57", "55P03"))
    else:
        # Without a server SQLSTATE only a lost or exhausted connection may
        # clear on retry. A Python-side error (a missing or extra row, a bad
        # statement or argument) repeats identically on every attempt.
        retry = isinstance(error, (sqlalchemy_exc.TimeoutError, sqlalchemy_exc.DisconnectionError))
        retry = retry or (
            isinstance(error, sqlalchemy_exc.DBAPIError)
            and (
                error.connection_invalidated
                or isinstance(
                    error, (sqlalchemy_exc.OperationalError, sqlalchemy_exc.InterfaceError)
                )
            )
        )
    return ApplicationError(
        "STORAGE_UNAVAILABLE", type="TRANSIENT" if retry else "INVALID", non_retryable=not retry
    )
