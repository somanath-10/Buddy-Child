"""Opt-in local evidence broker. Bytes and store handles never enter a workflow DTO."""

from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPException
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from temporalio.exceptions import ApplicationError

from buddy.artifact_service import ArtifactChain, ArtifactDenied, ArtifactService, StagedArtifact
from buddy.gateway.failures import is_transient
from buddy.goals.workflow import GoalState
from buddy.plans.validation import PlanContext, PlanRejected, StrategySelection, TaskProposal
from buddy.policy.canonical import FakePublish
from buddy.policy.service import ActionView
from buddy.tasks.execution import Execution, Work
from buddy.verification.fixture import fixture_preimage
from buddy.verification.runtime import VerifiedReceipt, verify_runtime
from common.actor import Actor, ProjectScope
from common.runtime_fixture import INPUT_BYTES, PATCH_DIGEST, README_BYTES, RunTaskSpec
from integrations.github.read_adapter import COMMIT_SHA, GitReadAdapter, SourceDenied


def _outage(error: BaseException) -> bool:
    """A transport fault anywhere in the suppressed context chain, not a verdict.

    The artifact service and the store wrap every fault in an opaque error and keep
    its trigger only as context. A missing, corrupt or unauthenticated object is a
    BlobError with no transport fault behind it.
    """
    seen: BaseException | None = error
    for _ in range(8):
        if seen is None:
            return False
        if isinstance(seen, (OSError, HTTPException)):
            return True
        seen = seen.__context__
    return False


def _failure(error: Exception, denied: str) -> ApplicationError:
    """Only a verdict on the evidence is final. An unreachable store or database is not.

    Messages are fixed codes: transport and encryption errors can include private
    configuration. An exhausted TRANSIENT fault is reviewed, never a failed task.
    """
    if _outage(error) or (isinstance(error, SQLAlchemyError) and is_transient(error)):
        return ApplicationError("ARTIFACT_STORAGE_UNAVAILABLE", type="TRANSIENT")
    return ApplicationError(denied, type="DENIED", non_retryable=True)


def _scope(state: GoalState) -> ProjectScope:
    return ProjectScope(state.goal.project_id, Actor(state.goal.actor_id))


def _chain(work: Execution, name: str, action_id: UUID | None = None) -> ArtifactChain:
    proof = work.work[name].proof
    if proof is None:
        raise PlanRejected("MISSING_VERIFICATION")
    return ArtifactChain(
        work.context.goal_id, work.context.revision, name, proof.attempt_id, proof.id, action_id
    )


async def bind_action(
    service: ArtifactService, state: GoalState, work: Execution, view: ActionView
) -> None:
    """Link the exact canonical provenance bytes, never a patch or a hash string."""
    action = view.action
    if (
        work.context.is_runtime
        or action.task_id != "verify"
        or not isinstance(action.payload, FakePublish)
    ):
        raise PlanRejected("INVALID_ARTIFACT_ACTION")
    try:
        await service.link_action(
            state.conn,
            _scope(state),
            _chain(work, "verify", UUID(action.action_id)),
            expected_sha256=action.payload.artifact_sha256,
        )
    except ArtifactDenied:
        raise PlanRejected("INVALID_ARTIFACT_ACTION") from None


@dataclass(frozen=True, slots=True)
class ReadChecks:
    scope: ProjectScope
    inputs: tuple[tuple[ArtifactChain, str], ...]

    @classmethod
    def from_work(
        cls, state: GoalState, work: Execution, names: list[str], *, action_id: str | None = None
    ) -> "ReadChecks":
        inputs = []
        for name in names:
            proof = work.work[name].proof
            if proof is None:
                raise PlanRejected("DEPENDENCY_NOT_VERIFIED")
            digest = PATCH_DIGEST if work.context.is_runtime else proof.digest
            key = UUID(action_id) if action_id and name == "verify" else None
            inputs.append((_chain(work, name, key), digest))
        return cls(_scope(state), tuple(inputs))

    async def verify(self, service: ArtifactService) -> None:
        """Use the authenticated service, not object names supplied by a runner."""
        try:
            for chain, digest in self.inputs:
                content = await service.read_verified(self.scope, chain, expected_sha256=digest)
                if sha256(content).hexdigest() != digest:
                    raise ArtifactDenied()
        except Exception as error:
            raise _failure(error, "ARTIFACT_UNVERIFIED") from None


@dataclass(frozen=True, slots=True)
class TaskArtifacts:
    """Process-local copy of trusted pins; no live transaction during object I/O."""

    service: ArtifactService
    check: ReadChecks
    context: PlanContext
    task: TaskProposal
    selection: StrategySelection
    draft: str
    dependencies: dict[str, str]

    @classmethod
    async def capture(
        cls, service: ArtifactService, state: GoalState, work: Execution, item: Work
    ) -> "TaskArtifacts":
        if work.context.is_runtime:
            # This adapter is a closed in-memory export, never network I/O.
            # The unmodified sealed image already contains exactly these two files.
            try:
                broker = await GitReadAdapter.for_project(state.conn, work.project)
                snapshot = broker.export(COMMIT_SHA)
            except SourceDenied:
                raise PlanRejected("UNAPPROVED_SNAPSHOT") from None
            if snapshot != {"calc.py": INPUT_BYTES, "README.md": README_BYTES}:
                raise PlanRejected("UNAPPROVED_SNAPSHOT")
        return cls(
            service,
            ReadChecks.from_work(state, work, item.task.depends_on),
            work.context,
            item.task,
            item.selection,
            work.draft,
            work.dependencies(item),
        )

    async def stage(self, output: object, spec: RunTaskSpec | None) -> StagedArtifact | None:
        """Invalid outputs still go to Tasks for its ordinary failed-attempt record."""
        try:
            if spec is not None:
                if type(output) is not VerifiedReceipt or not verify_runtime(
                    output, spec, self.draft, self.dependencies
                ):
                    return None
                return await self.service.stage(
                    self.check.scope,
                    output.check.patch,
                    media_type="text/x-diff",
                    expected_sha256=output.check.patch_digest,
                )
            content = fixture_preimage(
                output, self.task, self.selection, self.context, self.draft, self.dependencies
            )
            if content is None:
                return None
            return await self.service.stage(
                self.check.scope,
                content,
                media_type="application/json",
                expected_sha256=sha256(content).hexdigest(),
            )
        except Exception as error:
            raise _failure(error, "ARTIFACT_UNAVAILABLE") from None

    async def finalize(self, work: Execution, staged: StagedArtifact | None) -> None:
        """Under the renewed lock, after the result/attempt writes, before commit."""
        try:
            if staged is None or staged.evidence.mode != self.service.backend_mode:
                raise PlanRejected("MISSING_ARTIFACT")
            await self.service.finalize(work.conn, staged, _chain(work, self.task.task_id))
        except ArtifactDenied:
            raise PlanRejected("ARTIFACT_NOT_LINKED") from None
