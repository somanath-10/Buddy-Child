"""Tasks owns attempt fences and evidence. The caller already holds the goal lock."""

from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.audit.repository import append_audit
from buddy.plans.validation import (
    PlanContext,
    PlanProposal,
    PlanRejected,
    StrategySelection,
    TaskProposal,
    ValidatedPlan,
)
from buddy.tasks import runtime
from buddy.verification.failures import record_failure
from buddy.verification.fixture import fake_output, verify_fixture
from buddy.verification.runtime import FailedReceipt, VerifiedReceipt, verify_runtime
from common.runtime_fixture import REGISTRY_ID, RunTaskSpec

UNKNOWN = {"UNCERTAIN", "REQUIRES_REVIEW"}
FINAL = {"COMPLETED", "FAILED", "DENIED", "CANCELLED", "EXPIRED", "SKIPPED", "REQUIRES_REVIEW"}
MAX_ATTEMPTS = 3
TRANSITIONS = {
    "PENDING": {"READY"},
    "READY": {"RUNNING"},
    "RUNNING": {"VERIFYING", "RETRY_WAIT", "FAILED"},
    "VERIFYING": {"COMPLETED", "FAILED"},
    "RETRY_WAIT": {"READY"},
}

KEY = "project_id=:project AND goal_id=:goal AND revision=:revision AND task_id=:task"


@dataclass(frozen=True, slots=True)
class Attempt:
    id: UUID
    fence: int
    version: int


@dataclass(frozen=True, slots=True)
class Proof:
    id: UUID
    digest: str
    expires: datetime
    attempt_id: UUID


@dataclass(slots=True)
class Work:
    task: TaskProposal
    selection: StrategySelection
    status: str
    version: int
    fence: int
    proof: Proof | None = None


class Execution:
    def __init__(self, conn: AsyncConnection, project: UUID, context: PlanContext, draft: str):
        self.conn = conn
        self.project = project
        self.context = context
        self.draft = draft
        self.work: dict[str, Work] = {}
        self.scope = {"project": project, "goal": context.goal_id, "revision": context.revision}

    def dependencies(self, item: Work) -> dict[str, str]:
        return {
            name: proof.digest
            for name in item.task.depends_on
            if (proof := self.work[name].proof) is not None
        }

    def digest(self, item: Work, output: object) -> str | None:
        if self.context.is_runtime:
            return None
        return verify_fixture(
            output, item.task, item.selection, self.context, self.draft, self.dependencies(item)
        )

    async def load(self, validated: ValidatedPlan, *, readonly: bool = False) -> None:
        """Check trusted persisted pins, attempt identity, expiry, hash and parents in DAG order."""
        tasks = {t.task_id: t for t in PlanProposal.model_validate_json(validated.canonical).tasks}
        # Read-only consumers must already serialize changes through the scoped goal lock.
        task_lock = "" if readonly else " FOR NO KEY UPDATE OF t"
        rows = (
            (
                await self.conn.execute(
                    text(
                        """
            SELECT s.*,t.status,t.fence,t.version,t.required,
                   r.id AS result_id,r.evidence_digest,r.valid_until,r.attempt_id,
                   r.verified AND r.valid_until>clock_timestamp() AND
                   a.status IN ('COMPLETED','REUSED') AND a.evidence_ref=r.id AND
                   a.fence=t.fence AS valid
            FROM tasks.tasks t
            JOIN tasks.strategy_selections s USING(project_id,goal_id,revision,task_id,capability_id)
            LEFT JOIN tasks.task_results r USING(project_id,goal_id,revision,task_id,logical_work_id)
            LEFT JOIN tasks.task_attempts a ON a.id=r.attempt_id AND a.project_id=t.project_id
                AND a.goal_id=t.goal_id AND a.revision=t.revision AND a.task_id=t.task_id
            WHERE t.project_id=:project AND t.goal_id=:goal AND t.revision=:revision
        """
                        + task_lock
                    ),
                    self.scope,
                )
            )
            .mappings()
            .all()
        )
        by_task = {row["task_id"]: row for row in rows}
        if set(by_task) != set(tasks) or len(rows) != len(tasks):
            raise PlanRejected("TASK_SET_INVALID")
        edges = await self.conn.execute(
            text("""
            SELECT task_id,depends_on_task_id FROM tasks.task_dependencies
            WHERE project_id=:project AND goal_id=:goal AND revision=:revision
        """),
            self.scope,
        )
        if {(r.task_id, r.depends_on_task_id) for r in edges} != {
            (t.task_id, dep) for t in tasks.values() for dep in t.depends_on
        }:
            raise PlanRejected("TASK_EDGES_INVALID")
        for selection in validated.selections:
            name = selection.task_id
            row, task = by_task[name], tasks[name]
            pins = {
                **asdict(selection),
                "required": task.required,
                "scope_digest": self.context.scope_digest,
                "criteria_version": self.context.criteria_version,
                "strategy_catalog_version": self.context.strategy_catalog_version,
                "registry_manifest_id": self.context.registry_manifest_id,
            }
            if any(row[key] != value for key, value in pins.items()):
                raise PlanRejected("TASK_SELECTION_INVALID")
            item = Work(task, selection, row["status"], row["version"], row["fence"])
            self.work[name] = item
            if item.status == "COMPLETED" and row["valid"]:
                expected = (
                    await runtime.archived_digest(self, item, row["result_id"])
                    if self.context.is_runtime
                    else self.digest(item, fake_output())
                )
                if expected and expected == row["evidence_digest"]:
                    item.proof = Proof(
                        row["result_id"], expected, row["valid_until"], row["attempt_id"]
                    )

    def args(self, item: Work) -> dict[str, object]:
        return {
            **self.scope,
            "task": item.task.task_id,
            "fence": item.fence,
            "version": item.version,
            "status": item.status,
        }

    async def move(self, item: Work, status: str, *, bump: int = 0) -> None:
        if item.status in FINAL | UNKNOWN or (
            status != "CANCELLED" and status not in TRANSITIONS.get(item.status, set())
        ):
            raise PlanRejected("INVALID_TASK_TRANSITION")
        row = (
            await self.conn.execute(
                text(f"""
            UPDATE tasks.tasks SET status=:next,version=version+1,fence=fence+:bump
            WHERE {KEY} AND status=:status AND version=:version AND fence=:fence
            RETURNING version,fence
        """),
                {**self.args(item), "next": status, "bump": int(bump)},
            )
        ).one_or_none()
        if not row:
            raise PlanRejected("STALE_TASK")
        item.status, item.version, item.fence = status, row.version, row.fence
        await append_audit(
            self.conn,
            uuid4(),
            "task_state_changed",
            "allowed",
            project_id=self.project,
            target_id=item.selection.logical_work_id,
        )

    async def end_attempt(
        self,
        item: Work,
        status: str,
        *,
        error: str | None = None,
        attempt: Attempt | None = None,
        result: UUID | None = None,
    ) -> None:
        row = (
            await self.conn.execute(
                text(f"""
            UPDATE tasks.task_attempts SET status=:outcome, ended_at=clock_timestamp(),
                error_code=:error,evidence_ref=:result, heartbeat_at=clock_timestamp()
            WHERE {KEY} AND fence=:fence AND status='RUNNING'
                AND (CAST(:attempt AS uuid) IS NULL OR id=:attempt) RETURNING id
        """),
                {
                    **self.args(item),
                    "attempt": attempt.id if attempt else None,
                    "error": error,
                    "result": result,
                    "outcome": status,
                },
            )
        ).one_or_none()
        if row is None:
            raise PlanRejected("STALE_ATTEMPT")

    async def claim_runtime(
        self, item: Work, *, delivery: int | None, image_digest: str
    ) -> tuple[Attempt, RunTaskSpec]:
        if not self.context.is_runtime:
            raise PlanRejected("INVALID_RUNTIME_SCOPE")
        await runtime.authorize(self, item, image_digest)
        attempt = await self._claim(item, delivery=delivery)
        return attempt, await runtime.issue(self, item, attempt, image_digest)

    async def running_spec(self, item: Work) -> RunTaskSpec:
        if not self.context.is_runtime:
            raise PlanRejected("INVALID_RUNTIME_SCOPE")
        return await runtime.binding(self, item)

    async def claim(self, item: Work, *, delivery: int | None = None) -> Attempt:
        if self.context.is_runtime:
            raise PlanRejected("RUNTIME_DISPATCH_REQUIRED")
        return await self._claim(item, delivery=delivery)

    async def _claim(self, item: Work, *, delivery: int | None) -> Attempt:
        if any(not self.work[parent].proof for parent in item.task.depends_on):
            raise PlanRejected("DEPENDENCY_NOT_VERIFIED")
        if item.status not in {"PENDING", "READY", "RETRY_WAIT", "RUNNING"}:
            raise PlanRejected("TASK_NOT_READY")
        if item.fence >= MAX_ATTEMPTS:
            raise PlanRejected("ATTEMPT_LIMIT")
        # A delivery may have failed before the first DB commit. Pin its real
        # number so a delayed older request cannot supersede a newer claim.
        # Deliveries lost to a storage outage never ran, so they do not spend the
        # attempt limit: any number of them may still compete for the last fence.
        next_fence = item.fence + 1 if delivery is None else min(delivery, MAX_ATTEMPTS)
        if not item.fence < next_fence <= MAX_ATTEMPTS:
            raise PlanRejected("STALE_DELIVERY")
        if item.status == "RUNNING":
            await self.end_attempt(item, "SUPERSEDED", error="WORKER_REDELIVERED")
            await self.move(item, "RETRY_WAIT")
        if item.status != "READY":
            await self.move(item, "READY")
        await self.move(item, "RUNNING", bump=next_fence - item.fence)
        attempt = Attempt(uuid4(), item.fence, item.version)
        await self.conn.execute(
            text("""
            INSERT INTO tasks.task_attempts
                (id,project_id,goal_id,revision,task_id,attempt_no,fence,status)
            VALUES (:id,:project,:goal,:revision,:task,:fence,:fence,'RUNNING')
        """),
            {**self.args(item), "id": attempt.id},
        )
        return attempt

    async def resolve(
        self,
        item: Work,
        attempt: Attempt,
        output: object,
        *,
        transient: bool = False,
        reused: Proof | None = None,
    ) -> None:
        if (item.status, item.fence, item.version) != ("RUNNING", attempt.fence, attempt.version):
            raise PlanRejected("STALE_ATTEMPT")
        spec = None
        if self.context.is_runtime:
            spec = await self.running_spec(item)
            if attempt.id != spec.attempt_id or reused:
                raise PlanRejected("STALE_ATTEMPT")
            await runtime.authorize(self, item, spec.image_digest)
        if transient:
            status = "RETRY_WAIT" if item.fence < MAX_ATTEMPTS else "FAILED"
            await self.end_attempt(item, status, attempt=attempt, error="TRANSIENT_CONNECTION")
            await self.move(item, status)
            return
        await self.move(item, "VERIFYING")
        if spec:
            digest = (
                verify_runtime(output, spec, self.draft, self.dependencies(item))
                if await self.conn.scalar(
                    text("SELECT clock_timestamp() < :deadline"), {"deadline": spec.deadline}
                )
                else None
            )
        else:
            digest = self.digest(item, output)
        if not digest:
            if (
                spec
                and type(output) is FailedReceipt
                and await self.conn.scalar(
                    text("SELECT to_regclass('verification.failure_evidence') IS NOT NULL")
                )
            ):
                # Saved with the attempt it ends. It is never a task result or an approval input.
                await record_failure(self.conn, spec, output, self.draft, self.dependencies(item))
            await self.end_attempt(item, "FAILED", attempt=attempt, error="INVALID_EVIDENCE")
            await self.move(item, "FAILED")
            return
        if reused and digest != reused.digest:
            raise PlanRejected("EVIDENCE_MISMATCH")
        result = uuid4()
        expiry = (
            await self.conn.execute(
                text("""
            INSERT INTO tasks.task_results (
                id,project_id,goal_id,revision,task_id,attempt_id,logical_work_id,
                evidence_digest,verified,reused_from,valid_until
            ) VALUES (
                :id,:project,:goal,:revision,:task,:attempt,:work,:digest,true,:prior,
                COALESCE(CAST(:expires AS timestamptz),clock_timestamp()+INTERVAL '24 hours')
            ) RETURNING valid_until
        """),
                {
                    **self.args(item),
                    "id": result,
                    "attempt": attempt.id,
                    "work": item.selection.logical_work_id,
                    "digest": digest,
                    "prior": reused.id if reused else None,
                    "expires": reused.expires if reused else None,
                },
            )
        ).scalar_one()
        if spec:
            if type(output) is not VerifiedReceipt:
                raise PlanRejected("INVALID_RUNTIME_RECEIPT")
            await runtime.record(self, result, spec, output)
        await self.end_attempt(
            item, "REUSED" if reused else "COMPLETED", attempt=attempt, result=result
        )
        await self.move(item, "COMPLETED")
        item.proof = Proof(result, digest, expiry, attempt.id)

    async def reuse(self, old: "Execution") -> None:
        if self.project != old.project or self.context.goal_id != old.context.goal_id:
            raise PlanRejected("PLAN_SCOPE_MISMATCH")
        if self.context.is_runtime or old.context.is_runtime:
            # Every dispatch binds the exact attempt, lease, revision and verifier.
            return
        for name, item in self.work.items():
            prior = old.work.get(name)
            if prior and prior.proof and self.digest(item, fake_output()) == prior.proof.digest:
                attempt = await self.claim(item)
                await self.resolve(item, attempt, fake_output(), reused=prior.proof)

    async def stop(self, *, supersede: bool = False) -> None:
        """Fence active operations and close blocked children, preserving all evidence."""
        for item in self.work.values():
            if item.status in FINAL | UNKNOWN:
                continue
            if item.status == "RUNNING":
                await self.end_attempt(item, "SUPERSEDED" if supersede else "CANCELLED")
            await self.move(item, "CANCELLED", bump=1)


async def heartbeat(
    conn: AsyncConnection, attempt: Attempt, *, spec: RunTaskSpec | None = None
) -> None:
    # The legacy schema has no runtime_specs table. For isolated execution the
    # caller must provide the exact immutable dispatch, not just the attempt UUID.
    lease = (
        """
        AND EXISTS (
            SELECT 1 FROM tasks.runtime_specs s
            WHERE s.attempt_id=a.id AND s.spec_digest=:digest AND s.deadline>clock_timestamp()
        )
        """
        if spec is not None
        else "AND p.registry_manifest_id<>:manifest"
    )
    row = await conn.scalar(
        text(f"""
            UPDATE tasks.task_attempts a SET heartbeat_at=clock_timestamp()
            FROM tasks.tasks t
            JOIN plans.plan_revisions p USING(project_id,goal_id,revision)
            JOIN goals.goals g ON g.id=t.goal_id AND g.project_id=t.project_id
            WHERE a.id=:id AND a.fence=:fence AND a.status='RUNNING'
              AND (t.project_id,t.goal_id,t.revision,t.task_id,t.fence)
                 =(a.project_id,a.goal_id,a.revision,a.task_id,a.fence)
              AND t.status='RUNNING' AND t.version=:version
              AND p.status='ACTIVE' AND g.status='RUNNING' {lease}
            RETURNING a.id
        """),
        {
            "id": attempt.id,
            "fence": attempt.fence,
            "version": attempt.version,
            "digest": spec.digest if spec else None,
            "manifest": REGISTRY_ID,
        },
    )
    if not row:
        raise PlanRejected("STALE_ATTEMPT")


async def quarantine(conn: AsyncConnection, project: UUID, goal: UUID, revision: int) -> None:
    """Fence a corrupted or revoked plan without consuming it as trusted input.

    The caller holds the goal lock. Keep all prior evidence and unresolved
    external-effect states intact; no task may be resumed from this revision.
    """
    scope = {"project": project, "goal": goal, "revision": revision}
    await conn.execute(
        text("""
        UPDATE tasks.task_attempts SET status='CANCELLED',ended_at=clock_timestamp(),
            error_code='RECONCILIATION_REQUIRED'
        WHERE project_id=:project AND goal_id=:goal AND revision=:revision AND status='RUNNING'
    """),
        scope,
    )
    changed = await conn.execute(
        text("""
        WITH fenced AS (
            UPDATE tasks.tasks SET status='REQUIRES_REVIEW',version=version+1,fence=fence+1
            WHERE project_id=:project AND goal_id=:goal AND revision=:revision
              AND status IN ('PENDING','READY','RUNNING','RETRY_WAIT','VERIFYING',
                             'WAITING_OWNER','WAITING_APPROVAL','CANCEL_REQUESTED')
            RETURNING project_id,goal_id,revision,task_id
        )
        SELECT s.logical_work_id FROM fenced
        LEFT JOIN tasks.strategy_selections s USING(project_id,goal_id,revision,task_id)
    """),
        scope,
    )
    for row in changed:
        await append_audit(
            conn,
            uuid4(),
            "task_state_changed",
            "allowed",
            project_id=project,
            target_id=row.logical_work_id or goal,
        )
