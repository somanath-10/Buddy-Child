"""Default-deny authorization for scoped synthetic effects.

Load fresh authority under the caller's transaction at proposal, decision, claim and
pre-dispatch. Database failures propagate and abort that transaction; there is no
fallback allow or cached authority. A NEEDS_APPROVAL result is never a dispatch grant.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.goals.fixture_policy import FIXTURE_CRITERIA
from buddy.plans.repository import PlanRepository
from buddy.plans.validation import PlanContext, PlanRejected, validate_plan
from buddy.policy.canonical import (
    Action,
    Binding,
    CreatePullRequest,
    Digest,
    FakePublish,
    GithubOperation,
    PublishBranch,
    Ref,
    expected_receipt,
    parse_action,
)
from buddy.tasks.execution import Execution
from common.runtime_fixture import PATCH_DIGEST
from integrations.github.objects import BASE_SHA, COMMIT_SHA
from integrations.github.read_adapter import COMMIT_SHA as SOURCE_SHA256

# Diagnostic categories only; adding/removing a name here cannot grant authority.
_FORBIDDEN = frozenset(
    {
        "deploy",
        "merge",
        "delete",
        "force_push",
        "credential.read",
        "credential.write",
        "github.deploy",
        "github.merge",
        "github.delete",
        "github.force_push",
        "github.create_issue",
        "github.update_issue",
        "github.delete_issue",
    }
)


class _Pin(StrEnum):
    NEW_PROPOSAL = "new_proposal"


class Outcome(StrEnum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    NEEDS_APPROVAL = "NEEDS_APPROVAL"


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: Outcome
    reason: str


class InternalRead(Binding):
    """Closed, non-dispatchable read of this exact action's metadata. No payload."""

    operation: Literal["internal.read"]


class PolicyContext(Binding):
    """Trusted, transaction-local facts. Never accept this type from a client."""

    policy_version: Annotated[int, Field(ge=1, le=10_000)]
    enabled: bool
    kill_switch: bool
    goal_active: bool
    constraints_ok: bool
    target_id: Ref | None
    allowed_targets: frozenset[Ref]
    artifact_sha256: Digest | None
    evidence_expires_at: AwareDatetime | None = None
    max_attempts: Annotated[int, Field(ge=1, le=3)]
    budget_available: bool
    github_operation: GithubOperation | None = None
    branch_receipt_digest: Digest | None = None


def fixture_action_id(goal_id: UUID, revision: int) -> UUID:
    """Stable across retries; never reuse another revision's authorization."""
    return uuid5(goal_id, f"fake_publish:{revision}:verify")


def github_action_id(goal_id: UUID, revision: int, operation: GithubOperation) -> UUID:
    if operation not in ("github.publish_branch", "github.create_pull_request"):
        raise ValueError("unsupported publication operation")
    return uuid5(goal_id, f"{operation}:{revision}:verify")


def github_action(
    *, project_id: UUID, actor_id: UUID, goal_id: UUID, revision: int, operation: GithubOperation
) -> Action:
    """Construct only the sealed manifest. Proposal, approval and dispatch recheck its proof."""
    key = github_action_id(goal_id, revision, operation)
    branch = f"buddy/{goal_id.hex}/r{revision}"
    payload: PublishBranch | CreatePullRequest
    if operation == "github.publish_branch":
        payload = PublishBranch(
            operation=operation,
            installation_id="installation-a",
            repository_id="demo-a",
            branch=branch,
            base_sha=BASE_SHA,
            commit_sha=COMMIT_SHA,
            artifact_sha256=PATCH_DIGEST,
        )
    else:
        payload = CreatePullRequest(
            operation=operation,
            installation_id="installation-a",
            repository_id="demo-a",
            head_branch=branch,
            head_sha=COMMIT_SHA,
            base_branch="main",
            base_sha=BASE_SHA,
            title="Review verified fixture patch",
            body=f"Verified patch SHA256: {PATCH_DIGEST}; action: {key}",
        )
    return Action(
        schema_version=2,
        action_id=str(key),
        goal_id=str(goal_id),
        project_id=str(project_id),
        actor_scope_id=str(actor_id),
        task_id="verify",
        plan_revision=revision,
        payload=payload,
    )


def _matches_manifest(action: Action, context: PolicyContext) -> bool:
    """A PR needs its own exact action and the exact prior branch receipt; never just a SHA."""
    if (
        context.github_operation is None
        or context.artifact_sha256 != PATCH_DIGEST
        or context.evidence_expires_at is None
    ):
        return False
    try:
        project, actor, goal = map(
            UUID, (context.project_id, context.actor_scope_id, context.goal_id)
        )
    except ValueError:
        return False
    expected = github_action(
        project_id=project,
        actor_id=actor,
        goal_id=goal,
        revision=context.plan_revision,
        operation=context.github_operation,
    )
    if action != expected:
        return False
    if context.github_operation == "github.publish_branch":
        return True
    branch = github_action(
        project_id=project,
        actor_id=actor,
        goal_id=goal,
        revision=context.plan_revision,
        operation="github.publish_branch",
    )
    return context.branch_receipt_digest == expected_receipt(branch)


def resolve_fixture_target(scope_key: str, target: str | None) -> str | None:
    """The alias 'demo' must never be used as a claim key, hash input or provider target."""
    if scope_key in ("demo-a", "demo-b") and target and target.casefold() in ("demo", scope_key):
        return scope_key
    return None


def evaluate(
    action: object,
    context: PolicyContext | None,
    *,
    policy_version: int | None | _Pin = _Pin.NEW_PROPOSAL,
) -> Decision:
    """Pure decision. Only a new proposal may omit the separately pinned policy version."""
    if not isinstance(context, PolicyContext):
        return Decision(Outcome.DENY, "scope_or_policy_unavailable")
    try:
        ctx = PolicyContext.model_validate(context)
    except ValidationError:
        return Decision(Outcome.DENY, "invalid_policy")
    if ctx.kill_switch or not ctx.enabled:
        return Decision(Outcome.DENY, "policy_disabled")
    if policy_version is not _Pin.NEW_PROPOSAL and (
        type(policy_version) is not int or policy_version != ctx.policy_version
    ):
        return Decision(Outcome.DENY, "stale_policy")
    if not ctx.goal_active or not ctx.constraints_ok:
        return Decision(Outcome.DENY, "goal_restricted")
    # Only the exact typed internal read is eligible for ALLOW. All raw operations
    # (including deploy, merge, delete, credential access and unknowns) fail closed.
    try:
        if isinstance(action, InternalRead):
            request: InternalRead | Action = InternalRead.model_validate(action)
        elif isinstance(action, Action):
            request = parse_action(action)
        else:
            if isinstance(action, dict):
                payload = action.get("payload", action)
                operation = payload.get("operation") if isinstance(payload, dict) else None
                if isinstance(operation, str) and operation in _FORBIDDEN:
                    return Decision(Outcome.DENY, "forbidden_operation")
            return Decision(Outcome.DENY, "operation_not_allowed")
    except ValueError:
        return Decision(Outcome.DENY, "invalid_action")
    if any(getattr(request, key) != getattr(ctx, key) for key in Binding.model_fields):
        return Decision(Outcome.DENY, "binding_mismatch")
    if ctx.target_id is None or ctx.target_id not in ctx.allowed_targets:
        return Decision(Outcome.DENY, "target_not_allowed")
    if ctx.artifact_sha256 is None:
        return Decision(Outcome.DENY, "verified_evidence_required")
    if isinstance(request, InternalRead):
        return Decision(Outcome.ALLOW, "scoped_internal_read")
    if request.payload.target_id != ctx.target_id:
        return Decision(Outcome.DENY, "target_mismatch")
    if not ctx.budget_available:
        return Decision(Outcome.DENY, "attempt_budget_exhausted")
    if isinstance(request.payload, FakePublish):
        if (
            ctx.github_operation is not None
            or request.payload.artifact_sha256 != ctx.artifact_sha256
        ):
            return Decision(Outcome.DENY, "verified_evidence_required")
        return Decision(Outcome.NEEDS_APPROVAL, "protected_fake_publish")
    if not _matches_manifest(request, ctx):
        return Decision(Outcome.DENY, "unverified_github_manifest")
    return Decision(Outcome.NEEDS_APPROVAL, "protected_github_publication")


async def _verified_evidence(
    conn: AsyncConnection,
    project: UUID,
    goal: UUID,
    revision: int,
    draft: str,
    criteria: list[str],
) -> tuple[str, datetime] | None:
    """Revalidate the active DAG, every required proof, fence, hash and expiry."""
    latest = await PlanRepository(conn).latest(project, goal)
    if not latest or latest["revision"] != revision or latest["status"] != "ACTIVE":
        return None
    predicates = tuple(dict.fromkeys(p for c in criteria for p in FIXTURE_CRITERIA[c]))
    context = PlanContext(goal, revision, f"fixture:{project}", predicates)
    try:
        plan = validate_plan(latest["payload"], context, stored=True)
        if plan.plan_hash != latest["plan_hash"]:
            return None
        execution = Execution(conn, project, context, draft)
        await execution.load(plan, readonly=True)
    except PlanRejected:
        return None
    if any(w.task.required and not w.proof for w in execution.work.values()):
        return None
    review = execution.work.get("verify")
    if (
        review
        and review.task.required
        and review.proof
        and review.task.capability_id == "reviewer.verify"
        and any(c.predicate_id == "artifact_hash_verified" for c in review.task.success_criteria)
    ):
        # Preserve the whole prerequisite chain's earliest deadline: an upstream
        # result may expire while Executor waits for the target or ledger lock.
        deadline = min(
            w.proof.expires for w in execution.work.values() if w.task.required and w.proof
        )
        return review.proof.digest, deadline
    return None


async def load_context(conn: AsyncConnection, action: Action) -> PolicyContext | None:
    """Acquire the project/active owner/settings/goal locks BEFORE target and action.

    policy.lock_scope verifies membership and ownership. The goal lock serializes
    Tasks/Plans writes, so re-reading evidence requires no task UPDATE privileges.
    Executor independently enforces the attempt cap while claiming the ledger row.
    """
    try:
        action = parse_action(action)
        project, actor, goal = map(UUID, (action.project_id, action.actor_scope_id, action.goal_id))
    except ValueError:
        return None
    github = None if isinstance(action.payload, FakePublish) else action.payload.operation
    key = (
        github_action_id(goal, action.plan_revision, github)
        if github is not None
        else fixture_action_id(goal, action.plan_revision)
    )
    args = {"project": project, "actor": actor, "goal": goal, "action": key}
    if (
        await conn.scalar(text("SELECT policy.lock_scope(:project, :actor, :goal)"), args)
        is not True
    ):
        return None
    # Keep the historical path usable on the P05 schema. Never substitute a
    # fixture_publish requirement for the distinct Git opt-in on a runtime goal.
    requirement = (
        "JOIN goals.fixture_publish_requirements f ON f.goal_id=g.id"
        if github is None
        else "JOIN goals.github_publish_requirements f ON f.goal_id=g.id"
    )
    row = (
        await conn.execute(
            text(f"""
        SELECT p.scope_key, s.policy_version, s.enabled, s.kill_switch, s.targets, s.max_attempts,
               g.intent, g.status, g.target, g.constraints, g.criteria, g.draft_digest,
               policy.publish_scope_allowed(g.id) AS scope_allowed, l.attempt_no, l.state
        FROM identity.projects p
        JOIN policy.settings s ON s.project_id=p.id
        JOIN goals.goals g ON g.project_id=p.id AND g.actor_id=:actor AND g.id=:goal
        {requirement}
        LEFT JOIN policy.attempt_budget(:project,:actor,:action) l ON true
        WHERE p.id=:project AND p.active
    """),
            args,
        )
    ).one_or_none()
    if (
        row is None
        or not isinstance(row.targets, list)
        or not all(isinstance(t, str) for t in row.targets)
    ):
        return None
    active = row.status in ("RUNNING", "WAITING_OWNER")
    constraints_ok = (
        row.scope_allowed is True
        and row.intent == "review_repository"
        and isinstance(row.constraints, dict)
        and set(row.constraints) == {"deploy"}
        and row.constraints["deploy"] is False
        and isinstance(row.criteria, list)
        and 1 <= len(row.criteria) <= 8
        and all(isinstance(c, str) and c in FIXTURE_CRITERIA for c in row.criteria)
    )
    target = resolve_fixture_target(row.scope_key, row.target)
    evidence = None
    branch_receipt = None
    allowed = frozenset(row.targets)
    if github is not None:
        # A configured repository authorizes only the exact derived physical key,
        # never the repository string itself or a caller-provided feature ref.
        constraints_ok = constraints_ok and target == "demo-a" and row.criteria == ["tests_pass"]
        expected = github_action(
            project_id=project,
            actor_id=actor,
            goal_id=goal,
            revision=action.plan_revision,
            operation=github,
        )
        target = expected.payload.target_id
        allowed = frozenset({target}) if "demo-a" in allowed else frozenset()
    if active and constraints_ok and target in allowed and row.enabled and not row.kill_switch:
        if github is None:
            evidence = await _verified_evidence(
                conn, project, goal, action.plan_revision, row.draft_digest, row.criteria
            )
        else:
            proof = (
                await conn.execute(
                    text("""
                        SELECT * FROM policy.github_proof(:project,:actor,:goal,:revision)
                        WHERE valid_until > clock_timestamp()
                    """),
                    {**args, "revision": action.plan_revision},
                )
            ).one_or_none()
            if (
                proof is not None
                and proof.source_sha256 == SOURCE_SHA256
                and proof.base_sha == BASE_SHA
                and proof.commit_sha == COMMIT_SHA
                and proof.artifact_sha256 == PATCH_DIGEST
                and isinstance(proof.artifact_id, UUID)
            ):
                evidence = proof.artifact_sha256, proof.valid_until
                if proof.branch_action_id == github_action_id(
                    goal, action.plan_revision, "github.publish_branch"
                ):
                    branch_receipt = proof.branch_receipt_digest
    # Last permitted reservation remains authorized at the final pre-send check.
    budget = (
        row.attempt_no is None
        or row.attempt_no < row.max_attempts
        or (row.attempt_no == row.max_attempts and row.state in ("RESERVED", "EXECUTING"))
    )
    try:
        return PolicyContext(
            action_id=str(key),
            project_id=str(project),
            actor_scope_id=str(actor),
            goal_id=str(goal),
            task_id="verify",
            plan_revision=action.plan_revision,
            goal_active=active,
            constraints_ok=constraints_ok,
            policy_version=row.policy_version,
            enabled=row.enabled,
            kill_switch=row.kill_switch,
            target_id=target,
            allowed_targets=allowed,
            github_operation=github,
            branch_receipt_digest=branch_receipt,
            artifact_sha256=evidence[0] if evidence else None,
            evidence_expires_at=evidence[1] if evidence else None,
            max_attempts=row.max_attempts,
            budget_available=budget,
        )
    except ValidationError:
        return None
