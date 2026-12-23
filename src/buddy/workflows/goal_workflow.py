"""Replay-stable supervisor v1. Business records are read/written only by Activities.

Keep buddy-goals-v1 compatible with recorded histories. Guard future incompatible
changes with workflow.patched or drain v1 before routing new starts to a new queue.
"""

import re
from datetime import datetime, timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, TimeoutType
from temporalio.exceptions import TimeoutError as ActivityTimeout

from buddy.workflows.contracts import (
    COMMAND_SIGNAL,
    EXECUTOR_QUEUE,
    FINALIZATION_MEMO,
    FINALIZATION_UNCONFIRMED,
    START_COMMAND_MEMO,
    WORKFLOW_NAME,
    ActionRef,
    FinishRequest,
    PlanSnapshot,
    TaskRequest,
    TaskResult,
    start_command_id,
)
from buddy.workflows.signals import canonical_id

MAX_PARALLEL = 4
# Up to three 24-hour owner questions plus one hour of synthetic work.
GOAL_LIMIT = timedelta(hours=73)
# Repeat only the idempotent finalization transaction, never completed work.
FINALIZATION_BACKOFF = (10, 30, 120)
# A longer outage: about four more hours before the outcome is left unconfirmed.
FINALIZATION_OUTAGE_BACKOFF = (300, 900, 3600, 10800)
# Repeat a read-only snapshot load while storage is away, then every ten minutes
# until the goal's own deadline. No task is dispatched from a failed snapshot.
LOAD_OUTAGE_BACKOFF = (10, 30, 60, 120, 300, 600)
# Reads of one already-dispatched action. The Executor itself quarantines after
# its bounded answers; the later entries only outlast an unreachable provider.
RECONCILE_BACKOFF = (0, 2, 30, 60, 120, 300, 600, 900, 1800, 3600)
# Another action holds the same target, or the Executor never took this one.
TARGET_BACKOFF = (15, 30, 60, 120, 300)
OUTAGE_PATCH = "p04-outage-recovery-v1"
# No Executor worker took the Activity, so it had no effect. Wait for one until the
# goal's deadline, instead of treating the missing worker as an uncertain send.
EXECUTOR_ADMISSION_PATCH = "w-n8-executor-admission-v1"
EXECUTOR_START = timedelta(seconds=15)
EXECUTOR_WAITS = (10, 30, 60, 120, 300)
# Owner commands and outage waits add history without bound. Stop for review at a
# quiescent point, with no Activity in flight, long before Temporal's hard limit
# (51,200 events) would terminate the run. A publish phase adds at most ~10,000.
HISTORY_PATCH = "w6-history-budget-v1"
HISTORY_BUDGET = 20_000
# Histories that record this patch end a goal that reached GOAL_LIMIT as GOAL_LIMIT, not
# as an owner cancel. finish_goal closes its open question and records FAILED or PARTIAL.
GOAL_LIMIT_PATCH = "w7-goal-limit-reason-v1"
ADMISSION_BACKOFF = (5, 15, 45, 60)
# A stalled START is retried every five minutes. Outlast three lost replies.
LATE_ADMISSION_BACKOFF = (330, 330, 330)
LATE_ADMISSION_PATCH = "p04-late-start-binding-v1"
RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=2),
    maximum_attempts=3,
    non_retryable_error_types=["INVALID", "DENIED", "UNCERTAIN", "STALE_FENCE"],
)
# Temporal delivers a task many times during an outage. SQL still admits at most
# three attempts (tasks.MAX_ATTEMPTS), so more deliveries never mean more work.
TASK_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(minutes=2),
    maximum_attempts=70,
    non_retryable_error_types=["INVALID", "DENIED", "UNCERTAIN", "STALE_FENCE"],
)
TASK_OUTAGE_LIMIT = timedelta(hours=2)


def is_outage(error: ActivityError) -> bool:
    """Storage or worker unavailability only. Never a rejection or an unknown bug."""
    cause = error.cause
    return isinstance(cause, ActivityTimeout) or (
        isinstance(cause, ApplicationError) and cause.type == "TRANSIENT"
    )


def never_started(error: ActivityError) -> bool:
    """Only a schedule-to-start timeout proves that no worker ever received the task."""
    cause = error.cause
    return isinstance(cause, ActivityTimeout) and cause.type == TimeoutType.SCHEDULE_TO_START


def valid_plan(plan: PlanSnapshot) -> bool:
    """Check bounded references and DAG again at the scheduling boundary."""
    if not 1 <= plan.revision <= 3 or not 1 <= len(plan.tasks) <= 30:
        return False
    remaining = {t.task_id: set(t.depends_on) for t in plan.tasks}
    if len(remaining) != len(plan.tasks) or not any(t.required for t in plan.tasks):
        return False
    verified = {t.task_id for t in plan.tasks if t.verified}
    for task in plan.tasks:
        deps = remaining[task.task_id]
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", task.task_id)
            or len(task.depends_on) != len(deps)
            or not deps <= remaining.keys()
            or (task.verified and not deps <= verified)
        ):
            return False
    while remaining:
        ready = {key for key, deps in remaining.items() if not deps}
        if not ready:
            return False
        remaining = {k: v - ready for k, v in remaining.items() if k not in ready}
    return True


def ready_batch(plan: PlanSnapshot, attempted: set[str]) -> list[str]:
    verified = {t.task_id for t in plan.tasks if t.verified}
    return sorted(
        t.task_id
        for t in plan.tasks
        if not t.verified and t.task_id not in attempted and verified.issuperset(t.depends_on)
    )[:MAX_PARALLEL]


@workflow.defn(name=WORKFLOW_NAME)
class GoalWorkflow:
    def __init__(self) -> None:
        self._commands: set[str] = set()
        self._phase = "PLANNING"
        self._revision = 0
        self._peak = 0
        self._question_id: str | None = None
        self._action_id: str | None = None
        self._wait_reason: str | None = None

    @workflow.signal(name=COMMAND_SIGNAL)
    def command(self, command_id: str) -> None:
        # A signal during load/refresh must cause another read before dispatch.
        if canonical_id(command_id):
            self._commands.add(command_id)

    @workflow.query(name="snapshot")
    def snapshot(self) -> dict[str, str | int | None]:
        return {
            "phase": self._phase,
            "revision": self._revision,
            "question_id": self._question_id,
            "wait_reason": self._wait_reason,
            "action_id": self._action_id,
            "signal_count": len(self._commands),
            "peak_parallel": self._peak,
        }

    async def _load(self, goal_id: str, *, initial: bool) -> PlanSnapshot:
        snapshot: PlanSnapshot = await workflow.execute_activity(
            "load_plan" if initial else "refresh_goal",
            goal_id,
            result_type=PlanSnapshot,
            start_to_close_timeout=timedelta(seconds=20),
            schedule_to_close_timeout=timedelta(seconds=65),
            retry_policy=RETRY,
        )
        return snapshot

    async def _load_through_outage(
        self, goal_id: str, *, initial: bool, deadline: datetime
    ) -> PlanSnapshot:
        failures = 0
        while True:
            try:
                return await (
                    self._initial_plan(goal_id) if initial else self._load(goal_id, initial=False)
                )
            except ActivityError as error:
                delay = LOAD_OUTAGE_BACKOFF[min(failures, len(LOAD_OUTAGE_BACKOFF) - 1)]
                if (
                    not is_outage(error)
                    or not workflow.patched(OUTAGE_PATCH)
                    or workflow.now() + timedelta(seconds=delay) >= deadline
                ):
                    raise
            failures += 1
            await workflow.sleep(delay, summary="Await storage before reloading the goal")

    async def _initial_plan(self, goal_id: str) -> PlanSnapshot:
        # START is delivered over two systems. A Temporal worker can get its
        # task before relay commits the exact run ID or repairs a lost ACK.
        waits = [*ADMISSION_BACKOFF]
        extended = False
        while True:
            try:
                return await self._load(goal_id, initial=True)
            except ActivityError as error:
                cause = error.cause
                if not isinstance(cause, ApplicationError) or cause.type != "START_NOT_CONFIRMED":
                    raise
                if not waits and not extended and workflow.patched(LATE_ADMISSION_PATCH):
                    extended = True
                    waits = [*LATE_ADMISSION_BACKOFF]
                if not waits:
                    break
                await workflow.sleep(waits.pop(0), summary="Await committed relay run binding")
        raise ApplicationError("START_NOT_CONFIRMED", type="DENIED", non_retryable=True)

    async def _run_batch(self, goal_id: str, batch: list[str]) -> bool:
        """Schedule in order; drain all in-flight attempts before changing revision."""
        self._phase = "RUNNING"
        self._peak = max(self._peak, len(batch))
        handles = [
            workflow.start_activity(
                "run_task",
                TaskRequest(goal_id, self._revision, key),
                result_type=TaskResult,
                activity_id=f"r{self._revision}:{key}",
                start_to_close_timeout=timedelta(seconds=30),
                schedule_to_close_timeout=TASK_OUTAGE_LIMIT,
                heartbeat_timeout=timedelta(seconds=5),
                retry_policy=TASK_RETRY,
            )
            for key in batch
        ]
        review = False
        for key, handle in zip(batch, handles, strict=True):
            try:
                result: TaskResult = await handle
            except ActivityError as error:
                # A known rejection is a failed task. An exhausted, ambiguous
                # transport failure needs reconciliation, never blind re-dispatch.
                cause = error.cause
                if not isinstance(cause, ApplicationError) or cause.type not in {
                    "INVALID",
                    "DENIED",
                    "STALE_FENCE",
                    "TRANSIENT",
                }:
                    review = True
            else:
                if (
                    result.task_id != key
                    or result.status
                    not in {"COMPLETED", "FAILED", "CANCELLED", "DENIED", "SKIPPED"}
                    or result.verified != (result.status == "COMPLETED")
                ):
                    review = True
        return review

    async def _wait_for_command(self, generation: int, remaining: float) -> None:
        try:
            await workflow.wait_condition(
                lambda: len(self._commands) != generation,
                # The worker clock may run ahead of the database that decides
                # expiry. A small floor keeps that skew from becoming a tight loop.
                timeout=max(remaining, 2),
            )
        except TimeoutError:
            # A timer is only a wakeup. The Activity resolves answer vs expiry
            # with server time and a conditional DB transition.
            return

    async def _executor(self, name: str, ref: ActionRef, *, admission: bool = False) -> str:
        outcome: str = await workflow.execute_activity(
            name,
            ref.action_id,
            task_queue=EXECUTOR_QUEUE,
            result_type=str,
            schedule_to_start_timeout=EXECUTOR_START if admission else None,
            start_to_close_timeout=timedelta(seconds=30),
            schedule_to_close_timeout=timedelta(seconds=45),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )
        return outcome

    async def _publish(self, ref: ActionRef, deadline: datetime) -> str:
        """At most one provider send per approval, enforced by the Executor's ledger.

        Asking the Executor again is safe: with a ledger row it returns that row's
        state and never sends. It can only start work that it never recorded.
        """
        if not workflow.patched("p05-durable-publish-v2"):
            return await self._publish_v1(ref)
        self._phase = "EXECUTING"
        admission = workflow.patched(EXECUTOR_ADMISSION_PATCH)
        reads = holds = idle = 0
        sending = True
        recorded = False
        while workflow.now() < deadline:
            generation = len(self._commands)
            try:
                if sending:
                    outcome = await self._executor("execute_action", ref, admission=admission)
                else:
                    if reads >= len(RECONCILE_BACKOFF):
                        return "REQUIRES_REVIEW"
                    if RECONCILE_BACKOFF[reads]:
                        await workflow.sleep(
                            RECONCILE_BACKOFF[reads], summary="Reconcile existing action by ID"
                        )
                    reads += 1
                    outcome = await self._executor("reconcile_action", ref, admission=admission)
            except ActivityError as error:
                if not admission or not never_started(error):
                    outcome = "UNKNOWN"
                else:
                    # No Executor worker received it: no send and no read happened.
                    delay = EXECUTOR_WAITS[min(idle, len(EXECUTOR_WAITS) - 1)]
                    idle += 1
                    if not sending:
                        reads -= 1  # An unperformed read does not spend the budget.
                        await workflow.sleep(delay, summary="Await an Executor worker")
                        continue
                    await self._wait_for_command(generation, delay)
                    if not recorded and len(self._commands) != generation:
                        # Nothing is in doubt: reload, so a cancel or revocation applies.
                        return "RELOAD"
                    continue
            idle = 0
            # These are hints only. finish_goal independently loads the
            # exact immutable action, approval and authoritative ledger.
            if outcome == "SUCCEEDED":
                return "VERIFY"
            if outcome == "FAILED_DEFINITE":
                return "RECHECK_ACTION"
            if outcome == "DENIED" and sending:
                return "FAILED"
            if outcome in {"BUSY", "DENIED"}:
                # BUSY: another action holds this target. DENIED on a read: there is
                # no ledger row, so the Executor never took the send. Ask it again;
                # it rechecks the approval, its expiry and the goal every time.
                self._phase = "EXECUTING"
                delay = TARGET_BACKOFF[min(holds, len(TARGET_BACKOFF) - 1)]
                holds += 1
                await self._wait_for_command(generation, delay)
                sending = True
                continue
            if outcome not in {"UNKNOWN", "RESERVED", "EXECUTING", "RECONCILING"}:
                return "REQUIRES_REVIEW"
            if sending:
                sending = False
                recorded = True
                await self._record_uncertainty(ref)
            self._phase = "UNCERTAIN"
        return "REQUIRES_REVIEW"

    async def _record_uncertainty(self, ref: ActionRef) -> None:
        """Commit the goal projection before the first read. This worker cannot alter
        the ledger, and failing to show the state must not stop reconciliation."""
        try:
            await workflow.execute_activity(
                "record_uncertainty",
                ref,
                start_to_close_timeout=timedelta(seconds=20),
                schedule_to_close_timeout=timedelta(seconds=65),
                retry_policy=RETRY,
            )
        except ActivityError:
            workflow.logger.warning("Uncertain action could not be shown yet; reconciling anyway")

    async def _publish_v1(self, ref: ActionRef) -> str:
        """Frozen for histories recorded before p05-durable-publish-v2."""
        self._phase = "EXECUTING"
        # A stale executor lease lasts 30s. Bounded durable delays allow a
        # crashed reservation to become reconcilable without a second send.
        for delay in (None, 0, 2, 30, 5):
            if delay == 0 and workflow.patched("p05-durable-uncertainty-v1"):
                # Commit the goal projection before the first read. This worker
                # cannot alter the ledger or trust a failed Activity as a receipt.
                await workflow.execute_activity(
                    "record_uncertainty",
                    ref,
                    start_to_close_timeout=timedelta(seconds=20),
                    schedule_to_close_timeout=timedelta(seconds=65),
                    retry_policy=RETRY,
                )
            if delay is not None:
                self._phase = "UNCERTAIN"
                if delay:
                    await workflow.sleep(delay, summary="Reconcile existing action by ID")
            try:
                outcome: str = await workflow.execute_activity(
                    "execute_action" if delay is None else "reconcile_action",
                    ref.action_id,
                    task_queue=EXECUTOR_QUEUE,
                    result_type=str,
                    start_to_close_timeout=timedelta(seconds=30),
                    schedule_to_close_timeout=timedelta(seconds=45),
                    retry_policy=RetryPolicy(maximum_attempts=1),
                )
            except ActivityError:
                continue
            # These are hints only. finish_goal independently loads the
            # exact immutable action, approval and authoritative ledger.
            if outcome == "SUCCEEDED":
                return "VERIFY"
            if outcome == "FAILED_DEFINITE":
                return "RECHECK_ACTION"
            if outcome in {"DENIED", "BUSY"}:
                return "FAILED"
            if outcome not in {"UNKNOWN", "RESERVED", "EXECUTING", "RECONCILING"}:
                return "REQUIRES_REVIEW"
        return "REQUIRES_REVIEW"

    async def _supervise(self, goal_id: str) -> str:
        deadline = workflow.info().start_time + GOAL_LIMIT
        action_protocol = workflow.patched("p05-action-approval-v1")
        github_protocol = workflow.patched("p08-verified-github-stages-v1")
        branch_sent: str | None = None
        sent: set[tuple[str, int]] = set()
        questions: set[str] = set()
        attempted: set[str] = set()
        previous: dict[str, tuple[list[str], bool]] = {}
        initial = True
        while True:
            length = workflow.info().get_current_history_length()
            if length >= HISTORY_BUDGET and workflow.patched(HISTORY_PATCH):
                return "REQUIRES_REVIEW"
            generation = len(self._commands)
            plan = await self._load_through_outage(goal_id, initial=initial, deadline=deadline)
            initial = False
            if plan.cancelled or workflow.now() >= deadline:
                self._revision = plan.revision
                if not plan.cancelled and workflow.patched(GOAL_LIMIT_PATCH):
                    return "GOAL_LIMIT"
                return "CANCEL_REQUESTED"
            if github_protocol and plan.publication_blocked:
                return "FAILED"
            if not valid_plan(plan) or plan.revision not in {self._revision, self._revision + 1}:
                return "REQUIRES_REVIEW"
            shape = {t.task_id: (t.depends_on, t.required) for t in plan.tasks}
            if plan.revision != self._revision:
                self._revision = plan.revision
                if github_protocol:
                    if branch_sent is not None:
                        return "REQUIRES_REVIEW"
                    self._question_id = None
                self._action_id = None
                attempted.clear()
                previous = shape
            elif previous != shape:
                return "REQUIRES_REVIEW"
            if generation != len(self._commands):
                continue
            if plan.decision in ("DECLINED", "EXPIRED"):
                return plan.decision
            if plan.decision == "OPEN":
                if not plan.question_id or plan.expires_at_ms is None:
                    return "REQUIRES_REVIEW"
                questions.add(plan.question_id)
                if len(questions) > 3:
                    return "REQUIRES_REVIEW"
                if (
                    plan.action_id
                    or plan.action_state
                    or plan.wait_reason not in (None, "QUESTION")
                ):
                    return "REQUIRES_REVIEW"
                self._phase, self._question_id = "WAITING_OWNER", plan.question_id
                self._wait_reason = "QUESTION"
                expires = min(plan.expires_at_ms, int(deadline.timestamp() * 1000))
                remaining = expires / 1000 - workflow.now().timestamp()
                await self._wait_for_command(generation, remaining)
                continue
            if plan.decision not in (None, "ANSWERED") or (
                (self._question_id or plan.question_id) and plan.decision != "ANSWERED"
            ):
                return "REQUIRES_REVIEW"
            self._question_id = self._wait_reason = None
            github_stage = plan.github_operation if github_protocol else None
            if branch_sent is not None:
                if github_stage != "github.create_pull_request" or plan.action_id == branch_sent:
                    return "REQUIRES_REVIEW"
            elif github_stage not in (None, "github.publish_branch"):
                return "REQUIRES_REVIEW"
            if (
                self._action_id
                or plan.action_id
                or plan.action_state
                or plan.wait_reason
                or github_stage
            ):
                if (
                    not action_protocol
                    or not plan.action_id
                    or not canonical_id(plan.action_id)
                    or (self._action_id and self._action_id != plan.action_id)
                ):
                    return "REQUIRES_REVIEW"
                self._action_id = plan.action_id
                if plan.action_state in {"DENIED", "EXPIRED", "INVALIDATED", "REVOKED"}:
                    return "FAILED"
                if not all(t.verified or not t.required for t in plan.tasks):
                    return "REQUIRES_REVIEW"
                if plan.wait_reason == "ACTION_APPROVAL":
                    if (
                        plan.action_state not in {"NEEDS_APPROVAL", "APPROVED"}
                        or plan.expires_at_ms is None
                    ):
                        return "REQUIRES_REVIEW"
                    self._phase, self._wait_reason = "WAITING_OWNER", "ACTION_APPROVAL"
                    expires = min(plan.expires_at_ms, int(deadline.timestamp() * 1000))
                    await self._wait_for_command(
                        generation, expires / 1000 - workflow.now().timestamp()
                    )
                    continue
                if (
                    plan.action_state != "APPROVED"
                    or plan.wait_reason is not None
                    or plan.action_version is None
                    or plan.action_version < 2
                ):
                    return "REQUIRES_REVIEW"
                grant = (plan.action_id, plan.action_version)
                attempts = (
                    sum(key == plan.action_id for key, _ in sent) if github_stage else len(sent)
                )
                if grant in sent or attempts >= 3:
                    return "FAILED"
                sent.add(grant)
                outcome = await self._publish(
                    ActionRef(goal_id, plan.revision, plan.action_id, plan.action_version),
                    deadline,
                )
                if outcome == "RELOAD":
                    # The Executor never received the send. Recheck authority first.
                    sent.discard(grant)
                    continue
                if outcome == "VERIFY" and github_stage == "github.publish_branch":
                    # This is only a hint to reload. The next Activity must verify
                    # the exact SQL receipt AND independent provider readback.
                    branch_sent = plan.action_id
                    self._action_id = None
                    continue
                if outcome == "RECHECK_ACTION":
                    # A branch preflight refusal may lead to a new revision
                    # only on proven drift. A PR refusal never revises a branch.
                    if github_stage == "github.create_pull_request":
                        return "FAILED"
                    continue
                return outcome
            batch = ready_batch(plan, attempted)
            if not batch:
                return (
                    "VERIFY" if all(t.verified or not t.required for t in plan.tasks) else "FAILED"
                )
            attempted.update(batch)
            if await self._run_batch(goal_id, batch):
                return "REQUIRES_REVIEW"
            # Always refresh here, not just on signals: cancellation or a new
            # revision may have committed while its relay command is still pending.

    @workflow.run
    async def run(self, goal_id: str) -> str:
        if not canonical_id(goal_id) or workflow.info().workflow_id != f"goal:{goal_id}":
            raise ApplicationError("INVALID_GOAL_ID", type="INVALID", non_retryable=True)
        # An opaque, deterministic start marker is a correlation check, not a
        # secret. Only the trusted relay may start workflows in this namespace;
        # Activities independently check the committed, managed goal in SQL.
        memo = workflow.info().raw_memo.get(START_COMMAND_MEMO)
        if (
            memo is None
            or memo.metadata.get("encoding") != b"json/plain"
            or memo.data != f'"{start_command_id(goal_id)}"'.encode()
        ):
            raise ApplicationError("UNBOUND_WORKFLOW_START", type="DENIED", non_retryable=True)
        try:
            reason = await self._supervise(goal_id)
        except ActivityError as error:
            # No task may be dispatched from an unconfirmed or failed snapshot.
            cause = error.cause
            if isinstance(cause, ApplicationError) and cause.type in {
                "START_CONFLICT",
                "START_NOT_CONFIRMED",
            }:
                raise ApplicationError(
                    "UNCONFIRMED_RUN_BINDING", type="DENIED", non_retryable=True
                ) from None
            rejected = (
                not self._revision
                and isinstance(cause, ApplicationError)
                and cause.type in {"INVALID", "DENIED"}
            )
            reason = "FAILED" if rejected else "REQUIRES_REVIEW"
        self._wait_reason = None
        return await self._finalize(FinishRequest(goal_id, self._revision, reason))

    async def _finish(self, request: FinishRequest) -> str:
        status: str = await workflow.execute_activity(
            "finish_goal",
            request,
            result_type=str,
            start_to_close_timeout=timedelta(seconds=20),
            schedule_to_close_timeout=timedelta(seconds=65),
            retry_policy=RETRY,
        )
        if status not in {"COMPLETED", "FAILED", "PARTIAL", "CANCELLED", "REQUIRES_REVIEW"} or (
            status == "COMPLETED" and request.reason != "VERIFY"
        ):
            raise ApplicationError("UNCONFIRMED_OUTCOME", type="INVALID", non_retryable=True)
        return status

    async def _finalize(self, request: FinishRequest) -> str:
        for index, backoff in enumerate(
            (*FINALIZATION_BACKOFF, *FINALIZATION_OUTAGE_BACKOFF, None)
        ):
            self._phase = "VERIFYING"
            try:
                status = await self._finish(request)
            except (ActivityError, ApplicationError) as error:
                self._phase = "RECONCILING_FINALIZATION"
                if index >= len(FINALIZATION_BACKOFF) and not (
                    isinstance(error, ActivityError)
                    and is_outage(error)
                    and workflow.patched(OUTAGE_PATCH)
                ):
                    break
                if backoff is not None:
                    await workflow.sleep(backoff, summary="Retry idempotent goal finalization")
            else:
                self._phase = status
                return status
        # The SQL projection may still be stale during a storage outage. This
        # durable marker distinguishes an unconfirmed outcome from a DB-confirmed
        # REQUIRES_REVIEW. Do not infer, rerun work, or label the goal successful.
        workflow.upsert_memo({FINALIZATION_MEMO: FINALIZATION_UNCONFIRMED})
        self._phase = "REQUIRES_REVIEW"
        return self._phase
