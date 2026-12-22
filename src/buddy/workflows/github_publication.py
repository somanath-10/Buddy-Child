"""Sealed two-stage publication. The Activity has only the fake provider's reader."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.exceptions import ApplicationError

from buddy.goals.workflow import TERMINAL, GoalState, locked_goal
from buddy.plans.validation import PlanRejected
from buddy.policy.canonical import GithubOperation
from buddy.policy.engine import github_action, github_action_id
from buddy.policy.service import ActionView, propose, refresh_action
from buddy.tasks.execution import Execution
from buddy.verification.github import PublicationChecks, load_checks
from buddy.workflows.publication import Effect
from integrations.github.objects import BASE_SHA
from integrations.github.reconcile import INSTALLATION, REPOSITORY, GitReadback
from integrations.provider_types import ReadUnavailable

BRANCH: GithubOperation = "github.publish_branch"
PULL: GithubOperation = "github.create_pull_request"


@dataclass(frozen=True, slots=True)
class Stage:
    key: UUID
    decision: str
    ledger: str | None


async def _stages(state: GoalState) -> dict[str, Stage]:
    """Look up immutable IDs, never the latest action by wall clock or client order."""
    rows = await state.conn.execute(
        text("""
            SELECT p.id,p.operation,p.plan_revision,p.state,l.state AS ledger,t.state AS attempt,
                   (l.action_hash=p.action_hash AND l.resource_key=p.target_id AND NOT l.retryable
                    AND l.receipt_digest IS NULL AND l.external_ref IS NULL AND t.ended_at IS NOT NULL
                    AND a.decision='approve' AND a.actor_id=p.actor_id AND a.project_id=p.project_id
                    AND a.policy_version=p.policy_version
                    AND a.created_at<=t.started_at AND t.started_at<a.expires_at) AS refused
              FROM policy.action_proposals p
              LEFT JOIN executor.action_ledger l ON l.action_id=p.id
              LEFT JOIN executor.action_attempts t
                ON (t.action_id,t.attempt_no,t.approval_id,t.fence)
                  =(l.action_id,l.attempt_no,l.approval_id,l.fence)
              LEFT JOIN policy.approvals a
                ON (a.id,a.action_id,a.action_hash)=(l.approval_id,l.action_id,l.action_hash)
             WHERE p.goal_id=:goal
        """),
        {"goal": state.goal.id},
    )
    stages = {}
    for row in rows:
        if (
            row.operation not in (BRANCH, PULL)
            or row.id != github_action_id(state.goal.id, row.plan_revision, row.operation)
            or row.ledger != row.attempt
            or (row.ledger == "FAILED_DEFINITE" and not row.refused)
        ):
            raise PlanRejected("INVALID_GITHUB_BINDING")
        if row.plan_revision != state.revision:
            if (
                row.plan_revision > state.revision
                or row.ledger not in {None, "FAILED_DEFINITE"}
                or row.state not in {"EXPIRED", "DENIED", "INVALIDATED", "REVOKED"}
            ):
                raise PlanRejected("STALE_GITHUB_BINDING")
            continue
        stages[row.operation] = Stage(row.id, row.state, row.ledger)
    if PULL in stages and (BRANCH not in stages or stages[BRANCH].ledger != "SUCCEEDED"):
        raise PlanRejected("UNVERIFIED_BRANCH")
    return stages


async def invalidate_unsent(state: GoalState, *, replan: bool = False) -> bool:
    """Only unclaimed or independently fenced definite refusals can be superseded."""
    stages = await _stages(state)
    for stage in stages.values():
        if stage.ledger not in {None, "FAILED_DEFINITE"}:
            if replan:
                raise PlanRejected("ACTION_ALREADY_CLAIMED")
            continue
        await refresh_action(
            state.conn,
            project_id=state.goal.project_id,
            actor_id=state.goal.actor_id,
            action_id=stage.key,
            cancel=True,
        )
    return bool(stages)


@dataclass(frozen=True, slots=True)
class Observation:
    revision: int
    base: str | None
    checks: PublicationChecks | None
    exact: bool
    branch_refused: bool

    @property
    def moved(self) -> bool:
        return self.base is not None and self.base != BASE_SHA


async def observe(
    engine: AsyncEngine, goal_id: str, reader: GitReadback | None
) -> Observation | None:
    """Capture SQL proof under the lock. Read the provider only after releasing it."""
    if reader is None:
        return None
    async with locked_goal(engine, goal_id) as state:
        if (
            not state.requires_github
            or not state.latest
            or state.latest.status != "ACTIVE"
            or state.goal.status in TERMINAL
        ):
            return None
        work = await state.execution(state.revision)
        if not all(t.proof for t in work.work.values() if t.task.required):
            return None
        stages = await _stages(state)
        checks = None
        if BRANCH in stages and stages[BRANCH].ledger == "SUCCEEDED":
            checks = await load_checks(
                state, work, require_pr=PULL in stages and stages[PULL].ledger == "SUCCEEDED"
            )
    try:
        base = await reader.current_base(INSTALLATION, REPOSITORY)
        exact = checks is not None and await checks.verify(reader)
    except ReadUnavailable:
        # Retry the read. Unreadable is neither drift nor a failed verification.
        raise ApplicationError("PUBLICATION_READ_UNAVAILABLE", type="TRANSIENT") from None
    branch = stages.get(BRANCH)
    refused = bool(branch and branch.ledger == "FAILED_DEFINITE" and branch.decision == "APPROVED")
    return Observation(state.revision, base, checks, exact, refused)


async def branch_verified(
    state: GoalState, work: Execution, observation: Observation | None
) -> bool:
    return bool(
        observation
        and observation.revision == state.revision
        and observation.base == BASE_SHA
        and observation.exact
        and observation.checks is not None
        and observation.checks == await load_checks(state, work, require_pr=False)
    )


async def proposal(
    state: GoalState, work: Execution, ttl: int, observation: Observation | None
) -> ActionView | None:
    """None is a closed gate, not an implicitly successful no-op."""
    if (
        not state.requires_github
        or state.requires_publish
        or not state.requires_context
        or not work.context.is_runtime
        or set(work.work) != {"patch", "verify"}
        or not all(t.task.required and t.proof for t in work.work.values())
        or observation is None
        or observation.revision != state.revision
        or observation.base is None
    ):
        return None
    stages = await _stages(state)
    branch = stages.get(BRANCH)
    operation: GithubOperation = BRANCH
    if branch and branch.ledger is not None:
        if (
            branch.ledger != "SUCCEEDED"
            or branch.decision != "APPROVED"
            or not await branch_verified(state, work, observation)
            or (PULL in stages and stages[PULL].ledger is not None)
        ):
            return None
        operation = PULL
    elif observation.moved and (not branch or branch.decision != "APPROVED"):
        return None
    # A moved base with an existing approval can lead only to bounded replan
    # in the release step. No new proposal is offered on an unsupported pin.
    expected = github_action(
        project_id=state.goal.project_id,
        actor_id=state.goal.actor_id,
        goal_id=state.goal.id,
        revision=state.revision,
        operation=operation,
    )
    view = await propose(state.conn, action=expected, ttl_seconds=ttl)
    if view.action != expected:
        raise PlanRejected("INVALID_GITHUB_BINDING")
    return view


async def verify_outcome(
    state: GoalState, work: Execution, observation: Observation | None, *, verifying: bool
) -> Effect:
    """No success on an Activity hint. Preserve known effects and unresolved claims."""
    stages = await _stages(state)
    await invalidate_unsent(state)
    if any(s.ledger not in {None, "FAILED_DEFINITE", "SUCCEEDED"} for s in stages.values()):
        return "REVIEW"
    if not (BRANCH in stages and stages[BRANCH].ledger == "SUCCEEDED"):
        if verifying:
            return "REVIEW"
        return "PROVED_ABSENT" if any(s.ledger for s in stages.values()) else "UNMET"
    both = PULL in stages and stages[PULL].ledger == "SUCCEEDED"
    if (
        observation is None
        or observation.revision != state.revision
        or observation.checks is None
        or observation.checks != await load_checks(state, work, require_pr=both)
    ):
        return "REVIEW"
    # A moved base invalidates further publication. It does not erase the
    # independently fenced historical branch receipt and its immutable proof.
    if observation.moved and not both:
        return "VERIFIED_PARTIAL"
    if not observation.exact or observation.base != BASE_SHA:
        return "REVIEW"
    if not both or any(s.decision != "APPROVED" for s in stages.values()):
        return "VERIFIED_PARTIAL"
    return "SATISFIED"
