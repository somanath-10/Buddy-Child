"""Postgres-backed fixture Activities. Optional isolated fixture, no external writes."""

import asyncio
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio import activity
from temporalio.exceptions import ApplicationError

from buddy.artifact_service import ArtifactDenied, ArtifactService
from buddy.audit.repository import append_audit
from buddy.goals.workflow import TERMINAL, GoalState, locked_goal
from buddy.identity.repository import ScopeDenied
from buddy.notifier.outbox import renotify_approval
from buddy.owner_decisions.repository import create_question, refresh_question
from buddy.owner_decisions.schemas import Question
from buddy.plans.generation import (
    GenerationClaim,
    generation_digest,
    plan_claims_available,
    plan_claims_recoverable,
)
from buddy.plans.service import Planner, planning_prompt
from buddy.plans.validation import PlanContext, PlanRejected, ValidatedPlan, validate_plan
from buddy.policy.service import ActionConflict, ActionView
from buddy.shadow_observer.producer import ShadowProducer
from buddy.tasks.execution import MAX_ATTEMPTS, UNKNOWN, Attempt, Execution, heartbeat, quarantine
from buddy.verification.fixture import fake_output
from buddy.verification.outcomes import record_outcomes
from buddy.workflows import github_publication as github_flow
from buddy.workflows.contracts import (
    ActionRef,
    FinishRequest,
    PlanSnapshot,
    TaskRef,
    TaskRequest,
    TaskResult,
)
from buddy.workflows.evidence import ReadChecks, TaskArtifacts, bind_action
from buddy.workflows.publication import (
    invalidate_before_replan,
    needs_approval,
    proposal,
    record_pending,
    verify_outcome,
)
from buddy.workflows.runtime import RuntimeDispatch, alive
from common.runtime_fixture import RunTaskSpec
from common.strict_json import decode_json
from integrations.github.reconcile import GitReadback


@dataclass(frozen=True, slots=True)
class FixtureBehavior:
    """Only injected into a disposable test worker. Never read from an API or history."""

    fail_task: str | None = None
    transient_task: str | None = None
    pause_task: str | None = None
    pause_seconds: float = 0.0
    pause_after_commit: bool = False
    ask_owner: bool = False
    question_ttl_seconds: int = 86400
    replan_after: str | None = None
    wide_plan: bool = False
    optional_task: bool = False
    fake_publish: bool = False
    approval_ttl_seconds: int = 3600


def _fixture_plan(
    plan: ValidatedPlan, context: PlanContext, fixture: FixtureBehavior
) -> ValidatedPlan:
    if not (fixture.wide_plan or fixture.optional_task):
        return plan
    # Expand only the fixed synthetic plan, then run the full validator/selector again.
    payload = plan.payload
    inspect, verify = payload["tasks"]
    tasks = [inspect]
    if fixture.wide_plan:
        tasks.extend({**inspect, "task_id": f"inspect_{i}"} for i in range(1, 6))
        verify["depends_on"] = [task["task_id"] for task in tasks]
    if fixture.optional_task:
        tasks.append({**inspect, "task_id": "optional", "required": False})
    payload["tasks"] = [*tasks, verify]
    return validate_plan(
        payload,
        context,
        capture_shadow=bool(plan.shadow_intents),
        shadow_as_of=plan.shadow_intents[0].as_of if plan.shadow_intents else None,
    )


async def _question(state: GoalState, *, cancel: bool = False) -> Question | None:
    return await refresh_question(
        state.conn,
        project_id=state.goal.project_id,
        goal_id=state.goal.id,
        plan_revision=state.revision,
        cancel=cancel,
    )


@dataclass(frozen=True, slots=True)
class _ArtifactApproval:
    """Trusted Activity-local request; never returned to the scheduler."""

    plan: PlanSnapshot
    view: ActionView
    approval_id: UUID
    goal_version: int
    checks: ReadChecks
    service: ArtifactService
    base_moved: bool


def _checks(state: GoalState, work: Execution, action_id: str | None = None) -> ReadChecks:
    names = [name for name, task in work.work.items() if task.task.required or task.proof]
    # P08's dedicated link covers both approved actions and the same reviewed
    # diff. It is independently validated by Policy and the receipt verifier.
    return ReadChecks.from_work(
        state, work, names, action_id=None if state.requires_github else action_id
    )


async def _exact_approval(state: GoalState, view: ActionView) -> UUID:
    # The caller already holds the project/goal/action/approval locks.
    approved: UUID | None = await state.conn.scalar(
        text("""
            SELECT id FROM policy.approvals
            WHERE action_id=:action AND expected_version=:version-1 AND decision='approve'
              AND project_id=:project AND actor_id=:actor AND actor_scope_id=:scope
              AND action_hash=:hash AND policy_version=:policy
              AND expires_at>clock_timestamp()
        """),
        {
            "action": UUID(view.action.action_id),
            "version": view.version,
            "project": state.goal.project_id,
            "actor": state.goal.actor_id,
            "scope": str(state.goal.actor_id),
            "hash": view.action_hash,
            "policy": view.policy_version,
        },
    )
    if approved is None:
        raise PlanRejected("STALE_ARTIFACT_APPROVAL")
    return approved


async def _snapshot(
    state: GoalState,
    work: Execution,
    *,
    artifacts: ArtifactService | None,
    observation: github_flow.Observation | None = None,
    clarify: bool = False,
    create: bool = False,
    ttl: int = 86400,
    approval_ttl: int = 3600,
) -> PlanSnapshot | _ArtifactApproval:
    if state.goal.status not in {"RUNNING", "WAITING_OWNER"}:
        raise PlanRejected("GOAL_NOT_RUNNING")
    q = await _question(state)
    if clarify and not q:
        # Only the immutable, already committed draft may be reaffirmed.
        # No answer can relax its constraints or authorize publication.
        q = await create_question(
            state.conn,
            project_id=state.goal.project_id,
            goal_id=state.goal.id,
            plan_revision=state.revision,
            ttl_seconds=ttl,
            question_text_ref="clarify_fixture_scope",
            kind="clarification",
            choice_ids=(),
        )
    elif create and not q:
        q = await create_question(
            state.conn,
            project_id=state.goal.project_id,
            goal_id=state.goal.id,
            plan_revision=state.revision,
            ttl_seconds=ttl,
        )
    # Never let an answered question release an approval wait. The two
    # immutable decision records, deadlines and wakeups are independent.
    action = None
    if not q or q.state == "ANSWERED":
        if state.requires_github:
            if all(t.proof or not t.task.required for t in work.work.values()):
                action = await github_flow.proposal(state, work, approval_ttl, observation)
                if action is None:
                    return PlanSnapshot(state.revision, [], publication_blocked=True)
        else:
            action = await proposal(state, work, approval_ttl)
    if (
        not state.requires_github
        and artifacts
        and action
        and action.state in {"NEEDS_APPROVAL", "APPROVED"}
    ):
        await bind_action(artifacts, state, work, action)
    reason = None
    if q and q.state == "OPEN":
        reason = "QUESTION"
    elif action and await needs_approval(state, action):
        reason = "ACTION_APPROVAL"
    verify_before_release = (
        artifacts is not None
        and action is not None
        and action.state == "APPROVED"
        and reason is None
    )
    if reason and state.goal.status == "RUNNING":
        await state.move("WAITING_OWNER")
    if reason == "ACTION_APPROVAL" and action and action.state == "APPROVED":
        # The first approval was spent on a proven no-effect attempt.
        await renotify_approval(state.conn, UUID(action.action.action_id), action.version)
    elif not reason and state.goal.status == "WAITING_OWNER":
        if not action and not q:
            raise PlanRejected("OWNER_DECISION_MISSING")
        if not verify_before_release and (
            (action and action.state == "APPROVED") or (not action and q and q.state == "ANSWERED")
        ):
            await state.move("RUNNING")
    deadline = action.expires_at if action else q.expires_at if q else None
    tasks = [
        TaskRef(name, item.task.depends_on, item.task.required, item.proof is not None)
        for name, item in work.work.items()
    ]
    snapshot = PlanSnapshot(
        state.revision,
        tasks,
        question_id=str(q.id) if q else None,
        expires_at_ms=int(deadline.timestamp() * 1000) if deadline else None,
        decision=q.state if q else None,
        wait_reason=reason,
        action_id=action.action.action_id if action else None,
        action_state=action.state if action else None,
        action_version=action.version if action else None,
        github_operation=action.action.payload.operation
        if action and state.requires_github
        else None,
    )
    if verify_before_release and artifacts is not None and action is not None:
        return _ArtifactApproval(
            snapshot,
            action,
            await _exact_approval(state, action),
            state.goal.version,
            _checks(state, work, action.action.action_id),
            artifacts,
            bool(observation and observation.moved),
        )
    return snapshot


class GoalActivities:
    def __init__(
        self,
        engine: AsyncEngine,
        *,
        fixture: FixtureBehavior | None = None,
        runtime: RuntimeDispatch | None = None,
        artifacts: ArtifactService | None = None,
        github: GitReadback | None = None,
        shadow: ShadowProducer | None = None,
        require_plan_claims: bool = False,
    ):
        if artifacts is not None and artifacts.engine is not engine:
            raise ValueError("WRONG_ARTIFACT_ENGINE")
        if github is not None and (
            type(github) is not GitReadback
            or runtime is None
            or artifacts is None
            or artifacts.backend_mode != "managed_key"
            or (fixture and fixture.fake_publish)
        ):
            raise ValueError("LOCAL_GITHUB_FIXTURE_REQUIRED")
        self.github = github
        self.artifacts = artifacts
        self.runtime = runtime
        self.engine = engine
        self.fixture = fixture or FixtureBehavior()
        self.shadow = shadow
        self.planner = Planner(engine, capture_shadow=shadow is not None)
        # The service entrypoint requires claims. The exception is in-process
        # historical phase fixtures before migration 0021.
        self.require_plan_claims = require_plan_claims

    def _backend_mode(self) -> str:
        if self.artifacts is None:
            raise PlanRejected("ARTIFACT_BACKEND_REQUIRED")
        try:
            return self.artifacts.backend_mode
        except ArtifactDenied:
            raise PlanRejected("ARTIFACT_BACKEND_REQUIRED") from None

    def _store(self, state: GoalState) -> ArtifactService | None:
        if state.requires_github and (
            self.github is None or state.backend_mode != "managed_key" or state.requires_publish
        ):
            raise PlanRejected("GITHUB_FIXTURE_DISABLED")
        if not state.requires_context:
            return None
        if self._backend_mode() != state.backend_mode:
            raise PlanRejected("ARTIFACT_BACKEND_CHANGED")
        return self.artifacts

    async def _verify_artifacts(self, goal_id: str, revision: int) -> None:
        """Read back outside the transaction before a final success."""
        if self.artifacts is None:
            return  # The pinned backend is separately checked inside the locked transaction.
        async with locked_goal(self.engine, goal_id) as state:
            if not self._store(state) or state.cancelled or state.goal.status in TERMINAL:
                return
            checks = _checks(state, await state.execution(revision))
        await checks.verify(self.artifacts)

    async def _checked(
        self, goal_id: str, result: PlanSnapshot | _ArtifactApproval
    ) -> PlanSnapshot:
        if isinstance(result, PlanSnapshot):
            return result
        # A restart can retry this read. No WAITING_OWNER -> RUNNING release
        # has been committed, so even a direct Executor replay cannot reserve.
        await result.checks.verify(result.service)
        observation = await github_flow.observe(self.engine, goal_id, self.github)
        if result.plan.github_operation and (
            result.base_moved or (observation and observation.moved)
        ):
            if result.plan.github_operation == github_flow.BRANCH and result.plan.revision < 3:
                return await self.replan(goal_id, result.plan.revision)
            return PlanSnapshot(result.plan.revision, [], publication_blocked=True)
        async with locked_goal(self.engine, goal_id) as state:
            if state.cancelled:
                return PlanSnapshot(state.revision, [], cancelled=True)
            if (
                state.goal.status not in {"WAITING_OWNER", "RUNNING"}
                or state.goal.version != result.goal_version
                or self._store(state) is not result.service
            ):
                raise PlanRejected("STALE_ARTIFACT_APPROVAL")
            work = await state.execution(result.plan.revision)
            q = await _question(state)
            ttl = self.fixture.approval_ttl_seconds
            current = (
                await github_flow.proposal(state, work, ttl, observation)
                if state.requires_github
                else await proposal(state, work, ttl)
            )
            if (
                (q is not None and (str(q.id) != result.plan.question_id or q.state != "ANSWERED"))
                or (q is None and result.plan.question_id is not None)
                or current is None
                or current != result.view
                or await needs_approval(state, current)
                or await _exact_approval(state, current) != result.approval_id
                or _checks(state, work, current.action.action_id) != result.checks
            ):
                raise PlanRejected("STALE_ARTIFACT_APPROVAL")
            # The immutable action link was checked during verified read, and
            # this transaction rechecks its same chain/attempt and exact grant.
            if state.goal.status == "WAITING_OWNER":
                await state.move("RUNNING")
        return result.plan

    @activity.defn(name="load_plan")
    async def load_plan(self, goal_id: str) -> PlanSnapshot:
        return await self._checked(goal_id, await self._load_plan(goal_id))

    async def _load_plan(self, goal_id: str) -> PlanSnapshot | _ArtifactApproval:
        observation = await github_flow.observe(self.engine, goal_id, self.github)
        async with locked_goal(self.engine, goal_id) as state:
            if state.cancelled:
                return PlanSnapshot(state.revision, [], cancelled=True)
            if "tests_pass" in state.goal.criteria and (
                self.runtime is None or self.fixture.fake_publish or state.requires_publish
            ):
                raise PlanRejected("ISOLATED_FIXTURE_DISABLED")
            if state.goal.status == "COMMITTED":
                if self.artifacts is not None:
                    await state.pin_context(self._backend_mode())
                if self.fixture.fake_publish:
                    await state.pin_publication()
                if self.github is not None:
                    await state.pin_github()
                await state.move("PLANNING")
            store = self._store(state)
            if state.latest and state.latest.status == "ACTIVE":
                return await _snapshot(
                    state,
                    await state.execution(state.revision),
                    artifacts=store,
                    observation=observation,
                    approval_ttl=self.fixture.approval_ttl_seconds,
                )
            if state.goal.status != "PLANNING" or state.revision >= 3:
                raise PlanRejected("PLAN_NOT_AVAILABLE")
            context = await state.context(state.revision + 1)
            project = state.goal.project_id
            version = state.goal.version
            provenance = await state.provenance()
            # Use the clock in the already-required locked goal SELECT, before
            # choosing a strategy. A host/guest clock skew cannot manufacture
            # a later cutoff or drop otherwise valid observations.
            shadow_as_of = state.planning_db_as_of if self.shadow is not None else None
            context_digest = provenance.digest if provenance else None
            claim = None
            receipt = None
            claims_available = await plan_claims_available(state.conn)
            if self.require_plan_claims and not claims_available:
                raise PlanRejected("PLAN_GENERATION_SCHEMA_REQUIRED")
            if claims_available:
                claim = GenerationClaim(
                    project, context, generation_digest(planning_prompt(context, context_digest))
                )
                receipt = await claim.acquire(
                    state.conn,
                    shadow_as_of,
                    recoverable=await plan_claims_recoverable(state.conn),
                )

        # No open transaction or row lock across a planner call.
        try:
            if receipt is None:
                try:
                    proposed = await self.planner.generate(
                        project_id=project,
                        goal_id=context.goal_id,
                        revision=context.revision,
                        target_ref=context.target_ref,
                        required_predicates=context.required_predicates,
                        context_digest=context_digest,
                        shadow_as_of=shadow_as_of,
                    )
                except PlanRejected as error:
                    if claim is not None:
                        if await claim.defer(self.engine, error.code):
                            raise ApplicationError(error.code, type="TRANSIENT") from None
                        await claim.settle(self.engine, failure_code=error.code)
                    raise
                if claim is not None:
                    await claim.settle(self.engine, canonical_plan=proposed.canonical)
            else:
                if receipt.failure_code is not None:
                    raise PlanRejected(receipt.failure_code)
                if receipt.canonical_plan is None:
                    # Allow bounded Activity reads while another worker is in
                    # flight; an unknown claim never permits another model call.
                    raise ApplicationError("PLAN_GENERATION_UNCONFIRMED", type="TRANSIENT")
                try:
                    stored = decode_json(receipt.canonical_plan.encode())
                except (ValueError, RecursionError):
                    raise PlanRejected("PLAN_GENERATION_RECEIPT_INVALID") from None
                proposed = validate_plan(
                    stored,
                    context,
                    capture_shadow=self.shadow is not None and receipt.shadow_as_of is not None,
                    shadow_as_of=receipt.shadow_as_of,
                )
            validated = _fixture_plan(proposed, context, self.fixture)
        except PlanRejected as error:
            raise ApplicationError(error.code, type="INVALID", non_retryable=True) from None

        async with locked_goal(self.engine, goal_id) as state:
            if state.cancelled:
                return PlanSnapshot(state.revision, [], cancelled=True)
            if (
                state.latest
                and state.latest.status == "ACTIVE"
                and state.revision == context.revision
            ):
                return await _snapshot(
                    state,
                    await state.execution(state.revision),
                    artifacts=store,
                    observation=observation,
                    approval_ttl=self.fixture.approval_ttl_seconds,
                )
            if (
                state.goal.version != version
                or state.goal.status != "PLANNING"
                or state.revision + 1 != context.revision
                or await state.context(context.revision) != context
            ):
                raise PlanRejected("STALE_GOAL")
            # Replacing an open question invalidates its binding, not the
            # requirement to ask. Recover that requirement even after a restart.
            previous = await _question(state) if state.latest else None
            replace_open = previous is not None and previous.state == "CANCELLED"
            work = await state.publish(validated, provenance)
            result = await _snapshot(
                state,
                work,
                artifacts=self._store(state),
                clarify=provenance is not None and provenance.needs_clarification,
                create=(
                    replace_open
                    or (self.fixture.ask_owner and state.revision == 1)
                    or (state.requires_github and state.revision > 1)
                ),
                ttl=self.fixture.question_ttl_seconds,
                approval_ttl=self.fixture.approval_ttl_seconds,
            )

        # This only runs after the authoritative plan transaction has committed.
        # The bounded producer never waits for the database, advice API or learner.
        if self.shadow is not None:
            self.shadow.offer(validated.shadow_intents)
        return result

    async def replan(self, goal_id: str, expected_revision: int) -> PlanSnapshot:
        """Freeze & fence before planning. A retry can resume from persisted PLANNING."""
        async with locked_goal(self.engine, goal_id) as state:
            if state.cancelled:
                return PlanSnapshot(state.revision, [], cancelled=True)
            if state.revision != expected_revision or not 1 <= expected_revision < 3:
                raise PlanRejected("STALE_REVISION")
            if state.goal.status in {"RUNNING", "VERIFYING", "WAITING_OWNER"}:
                work = await state.execution(expected_revision)
                if any(item.status in UNKNOWN for item in work.work.values()):
                    raise PlanRejected("UNCERTAIN_WORK")
                had_action = (
                    await github_flow.invalidate_unsent(state, replan=True)
                    if state.requires_github
                    else await invalidate_before_replan(state)
                )
                q = await _question(state, cancel=True)
                if (
                    state.goal.status == "WAITING_OWNER"
                    and not had_action
                    and (
                        not q
                        or q.state != "CANCELLED"
                        or q.question_text_ref != "confirm_fixture_scope"
                        or q.task_id is not None
                    )
                ):
                    raise PlanRejected("QUESTION_NOT_REPLACEABLE")
                await work.stop(supersede=True)
                await record_outcomes(state, work)
                await state.change_plan("ACTIVE", "SUPERSEDED")
                await state.move("PLANNING")
                await append_audit(
                    state.conn,
                    uuid4(),
                    "goal_replanned_fixture",
                    "allowed",
                    project_id=state.goal.project_id,
                    target_id=state.goal.id,
                )
            elif state.goal.status != "PLANNING":
                raise PlanRejected("GOAL_NOT_RUNNING")
        return await self.load_plan(goal_id)

    @activity.defn(name="record_uncertainty")
    async def record_uncertainty(self, ref: ActionRef) -> None:
        async with locked_goal(self.engine, ref.goal_id) as state:
            await record_pending(state, ref)

    @activity.defn(name="refresh_goal")
    async def refresh_goal(self, goal_id: str) -> PlanSnapshot:
        return await self._checked(goal_id, await self._refresh_goal(goal_id))

    async def _refresh_goal(self, goal_id: str) -> PlanSnapshot | _ArtifactApproval:
        observation = await github_flow.observe(self.engine, goal_id, self.github)
        if (
            observation is not None
            and observation.branch_refused
            and observation.moved
            and observation.revision < 3
        ):
            # The provider may have detected drift after our last pre-send read.
            # Replan rechecks the fenced no-effect proof and closes the stale grant.
            return await self.replan(goal_id, observation.revision)
        async with locked_goal(self.engine, goal_id) as state:
            if state.goal.status == "UNCERTAIN":
                # A recheck hint never releases a pending or ambiguous attempt.
                work = await state.execution(state.revision)
                if state.requires_github:
                    if not await github_flow.branch_verified(state, work, observation):
                        raise PlanRejected("UNCERTAIN_WORK")
                else:
                    proof = await verify_outcome(state, work, verifying=True, recheck=True)
                    if proof != "PROVED_ABSENT":
                        raise PlanRejected("UNCERTAIN_WORK")
                await state.resolve_uncertainty()
                if not state.cancelled:
                    # Policy still checks the retry budget, prior approval and
                    # current scope. A fresh owner event is mandatory to send.
                    await state.move("WAITING_OWNER")
            if state.cancelled:
                return PlanSnapshot(state.revision, [], cancelled=True)
            if state.goal.status != "PLANNING":
                work = await state.execution(state.revision)
                trigger = self.fixture.replan_after
                if not (
                    state.goal.status == "RUNNING"
                    and state.revision == 1
                    and trigger
                    and trigger in work.work
                    and work.work[trigger].proof
                ):
                    return await _snapshot(
                        state,
                        work,
                        artifacts=self._store(state),
                        observation=observation,
                        approval_ttl=self.fixture.approval_ttl_seconds,
                    )
                return_revision = state.revision
            else:
                return_revision = None
        if return_revision:
            return await self.replan(goal_id, return_revision)
        return await self.load_plan(goal_id)

    async def _pause(self, request: TaskRequest, attempt: Attempt, *, committed: bool) -> None:
        if (
            self.fixture.pause_task not in {request.task_id, "*"}
            or attempt.fence != 1
            or committed != self.fixture.pause_after_commit
        ):
            return
        remaining = self.fixture.pause_seconds
        while remaining > 0:
            async with locked_goal(self.engine, request.goal_id) as state:
                if state.goal.status != "RUNNING" or state.revision != request.revision:
                    return
                if not committed:
                    await heartbeat(state.conn, attempt)
                if activity.in_activity():
                    activity.heartbeat(str(attempt.id), attempt.fence)
            await asyncio.sleep(min(0.5, remaining))
            remaining -= 0.5

    async def _claim(
        self, request: TaskRequest, retired: RunTaskSpec | None = None
    ) -> TaskResult | RunTaskSpec | tuple[Attempt, RunTaskSpec | None, TaskArtifacts | None]:
        key = request.task_id
        async with locked_goal(self.engine, request.goal_id) as state:
            work = await state.execution(request.revision)
            if key not in work.work:
                raise PlanRejected("TASK_NOT_FOUND")
            item = work.work[key]
            store = self._store(state)
            if item.proof:
                return TaskResult(key, "COMPLETED", True)
            delivery = activity.info().attempt if activity.in_activity() else None
            if (
                delivery is not None
                and not state.cancelled
                and item.status == "RUNNING"
                and item.fence >= MAX_ATTEMPTS
                and delivery > MAX_ATTEMPTS
            ):
                # The last permitted attempt was lost mid-flight. Its result is
                # unknown, so the supervisor must ask for review, not fail it.
                raise ApplicationError(
                    "LAST_ATTEMPT_UNCONFIRMED", type="UNCERTAIN", non_retryable=True
                )
            if work.context.is_runtime:
                if self.runtime is None or state.requires_publish or delivery is None:
                    raise PlanRejected("ISOLATED_FIXTURE_DISABLED")
                if item.status == "RUNNING":
                    if not item.fence < min(delivery, MAX_ATTEMPTS):
                        raise PlanRejected("STALE_DELIVERY")
                    prior = await work.running_spec(item)
                    if retired is None:
                        return prior
                    if prior != retired:
                        raise PlanRejected("STALE_ATTEMPT")
            if state.cancelled:
                return TaskResult(key, "CANCELLED")
            if state.goal.status != "RUNNING":
                raise PlanRejected("GOAL_NOT_RUNNING")
            q = await _question(state)
            if q and q.state != "ANSWERED":
                raise PlanRejected("QUESTION_NOT_ANSWERED")
            if item.status == "FAILED":
                return TaskResult(key, "FAILED")
            capture = await TaskArtifacts.capture(store, state, work, item) if store else None
            if work.context.is_runtime:
                if self.runtime is None or delivery is None:
                    raise PlanRejected("ISOLATED_FIXTURE_DISABLED")
                attempt, spec = await work.claim_runtime(
                    item, delivery=delivery, image_digest=self.runtime.sandbox.image_digest
                )
                return attempt, spec, capture
            return await work.claim(item, delivery=delivery), None, capture

    @activity.defn(name="run_task")
    async def run_task(self, request: TaskRequest) -> TaskResult:
        async with alive():
            return await self._run_task(request)

    async def _run_task(self, request: TaskRequest) -> TaskResult:
        key = request.task_id
        claim = await self._claim(request)
        if isinstance(claim, RunTaskSpec):
            if self.runtime is None:
                raise ApplicationError("RUNTIME_DISABLED", type="DENIED", non_retryable=True)
            await self.runtime.retire(claim, min(activity.info().attempt, MAX_ATTEMPTS))
            claim = await self._claim(request, retired=claim)
            if isinstance(claim, RunTaskSpec):
                raise ApplicationError("STALE_ATTEMPT", type="STALE_FENCE", non_retryable=True)
        if isinstance(claim, TaskResult):
            return claim
        attempt, spec, capture = claim
        if capture:
            await capture.check.verify(capture.service)
        output: object
        if spec is not None:
            if self.runtime is None:
                raise ApplicationError("RUNTIME_DISABLED", type="DENIED", non_retryable=True)
            output = await self.runtime.run(self.engine, request, attempt, spec)
            transient = False
        else:
            await self._pause(request, attempt, committed=False)
            if activity.in_activity():
                activity.heartbeat(str(attempt.id), attempt.fence)
            output = {} if key == self.fixture.fail_task else fake_output()
            transient = key == self.fixture.transient_task and attempt.fence == 1
        staged = await capture.stage(output, spec) if capture and not transient else None
        async with locked_goal(self.engine, request.goal_id) as state:
            if state.cancelled:
                return TaskResult(key, "CANCELLED")
            if state.goal.status != "RUNNING":
                raise PlanRejected("STALE_GOAL")
            work = await state.execution(request.revision)
            item = work.work[key]
            if self._store(state) is not (capture.service if capture else None):
                raise PlanRejected("STALE_ARTIFACT_REQUIREMENT")
            await work.resolve(item, attempt, output, transient=transient)
            if capture and item.proof:
                await capture.finalize(work, staged)
        # Raise only after the durable failure/attempt record commits.
        if item.status == "RETRY_WAIT":
            raise ApplicationError("TRANSIENT_CONNECTION", type="TRANSIENT")
        if not item.proof:
            raise ApplicationError("INVALID_EVIDENCE", type="INVALID", non_retryable=True)
        await self._pause(request, attempt, committed=True)
        return TaskResult(key, "COMPLETED", True)

    @activity.defn(name="finish_goal")
    async def finish_goal(self, request: FinishRequest) -> str:
        observation = None
        if self.github is not None:
            try:
                observation = await github_flow.observe(self.engine, request.goal_id, self.github)
            except ApplicationError as error:
                if error.type not in {"DENIED", "INVALID", "STALE_FENCE"}:
                    raise
                request = FinishRequest(request.goal_id, request.revision, "REQUIRES_REVIEW")
        if request.reason == "VERIFY" and self.artifacts is not None:
            try:
                await self._verify_artifacts(request.goal_id, request.revision)
            except ApplicationError as error:
                if error.type not in {"DENIED", "INVALID", "STALE_FENCE"}:
                    raise
                request = FinishRequest(request.goal_id, request.revision, "REQUIRES_REVIEW")
        async with locked_goal(self.engine, request.goal_id) as state:
            if state.goal.status in TERMINAL:
                return state.goal.status
            if request.reason not in {
                "VERIFY",
                "FAILED",
                "CANCEL_REQUESTED",
                "DECLINED",
                "EXPIRED",
                "REQUIRES_REVIEW",
                "GOAL_LIMIT",
            }:
                raise PlanRejected("INVALID_REASON")
            if state.revision != request.revision and not (
                request.revision == 0 and request.reason == "REQUIRES_REVIEW"
            ):
                raise PlanRejected("STALE_REVISION")
            if state.goal.status == "COMMITTED":
                await state.move("PLANNING")
            if (
                request.reason == "CANCEL_REQUESTED"
                and not state.cancelled
                and state.goal.status != "UNCERTAIN"
            ):
                await state.move("CANCEL_REQUESTED")
            review = request.reason == "REQUIRES_REVIEW"
            # The goal ran out of time; nobody cancelled it. Its open question is closed,
            # and it ends FAILED, or PARTIAL with verified work, unless an effect is unknown.
            limit = request.reason == "GOAL_LIMIT" and not state.cancelled
            useful = complete = False
            if state.latest:
                try:
                    self._store(state)
                    work = await state.execution(state.revision, status=state.latest.status)
                except (ScopeDenied, PlanRejected):
                    # Revocation or corrupt pins must not strand ongoing attempts or
                    # authorize a result. This path may only stop work and escalate.
                    if state.requires_github:
                        await github_flow.invalidate_unsent(state)
                    await quarantine(
                        state.conn, state.goal.project_id, state.goal.id, state.revision
                    )
                    await _question(state, cancel=True)
                    review = True
                else:
                    q = await _question(state, cancel=state.cancelled or review or limit)
                    if q and q.state == "OPEN":
                        raise PlanRejected("QUESTION_NOT_ANSWERED")
                    review |= any(t.status in UNKNOWN for t in work.work.values())
                    # Resolve the protected branch before inferring completion
                    # or cancellation from ordinary task evidence.
                    try:
                        verifying = request.reason == "VERIFY" and not state.cancelled
                        outcome_check = (
                            await github_flow.verify_outcome(
                                state, work, observation, verifying=verifying
                            )
                            if state.requires_github
                            else await verify_outcome(state, work, verifying=verifying)
                        )
                    except (ScopeDenied, PlanRejected, ActionConflict):
                        outcome_check = "REVIEW"
                    review |= outcome_check == "REVIEW"
                    if (
                        not review
                        and state.goal.status == "UNCERTAIN"
                        and (
                            (
                                request.reason == "VERIFY"
                                and outcome_check in {"SATISFIED", "VERIFIED_PARTIAL"}
                            )
                            or (
                                state.requires_github
                                and outcome_check
                                in {"SATISFIED", "VERIFIED_PARTIAL", "PROVED_ABSENT"}
                            )
                        )
                    ):
                        await state.resolve_uncertainty()
                    await work.stop()
                    await record_outcomes(state, work)
                    useful = (
                        any(t.proof for t in work.work.values())
                        or outcome_check == "VERIFIED_PARTIAL"
                    )
                    complete = (
                        state.latest.status == "ACTIVE"
                        and outcome_check == "SATISFIED"
                        and (not q or q.state == "ANSWERED")
                        and all(t.proof or not t.task.required for t in work.work.values())
                    )
            if review or state.goal.status == "UNCERTAIN":
                if state.goal.status != "UNCERTAIN":
                    await state.move("UNCERTAIN")
                outcome = "REQUIRES_REVIEW"
            elif state.cancelled:
                outcome = "PARTIAL" if useful else "CANCELLED"
            else:
                if state.goal.status == "RUNNING":
                    await state.move("VERIFYING")
                if complete and request.reason == "VERIFY" and state.goal.status == "VERIFYING":
                    outcome = "COMPLETED"
                else:
                    outcome = "PARTIAL" if useful else "FAILED"
            if limit:
                await append_audit(
                    state.conn,
                    uuid4(),
                    "goal_limit_reached",
                    "allowed",
                    project_id=state.goal.project_id,
                    target_id=state.goal.id,
                )
            await state.move(outcome)
            return outcome
