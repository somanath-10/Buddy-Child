import heapq
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from buddy.capability_registry import (
    REGISTRY,
    REGISTRY_MANIFEST_ID,
    RUNTIME_REGISTRY,
    STRATEGY_CATALOG_VERSION,
    CapabilityRejected,
    select_capability,
)
from common import runtime_fixture as fixture

type Ref = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")]


class PlanRejected(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Criterion(_Strict):
    predicate_id: Literal[
        "manifest_present",
        "artifact_hash_verified",
        "tests_pass",
        "benchmark_improved",
        "protected_receipt_verified",
    ]
    evidence_ref: Ref
    comparison: Literal["exists", "equals", "gte"]
    expected: (
        bool
        | Annotated[float, Field(ge=0, le=1_000_000)]
        | Annotated[str, Field(min_length=1, max_length=128)]
    )
    unit: Literal["boolean", "sha256", "percentage_points", "milliseconds"]


class TaskProposal(_Strict):
    task_id: Ref
    capability_id: Literal["builder.inspect", "builder.patch", "builder.test", "reviewer.verify"]
    task_type: Literal[
        "repository_review", "backend_optimization", "regression_test", "patch_preparation"
    ]
    strategy_proposal: Literal["inspect_first", "test_first", "baseline_first"]
    depends_on: Annotated[list[Ref], Field(max_length=30)]
    required: bool
    timeout_seconds: Annotated[int, Field(ge=1, le=600)]
    input_refs: Annotated[list[Ref], Field(max_length=20)]
    success_criteria: Annotated[list[Criterion], Field(min_length=1, max_length=10)]


class PlanProposal(_Strict):
    schema_version: Literal[2]
    goal_id: Ref
    revision: Annotated[int, Field(ge=1, le=3)]
    scope_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    registry_manifest_id: Ref
    strategy_catalog_version: Annotated[int, Field(ge=1, le=100)]
    criteria_version: Annotated[int, Field(ge=1, le=100)]
    tasks: Annotated[list[TaskProposal], Field(min_length=1, max_length=30)]


def canonical_json(value: object) -> str:
    """Project canonical JSON: sorted keys, UTF-8, no non-finite numbers."""
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


@dataclass(frozen=True, slots=True)
class PlanContext:
    goal_id: UUID
    revision: int
    target_ref: str
    required_predicates: tuple[str, ...] = ("manifest_present", "artifact_hash_verified")
    registry_manifest_id: str = ""
    strategy_catalog_version: int = STRATEGY_CATALOG_VERSION
    criteria_version: int = 1

    def __post_init__(self) -> None:
        if self.registry_manifest_id == "":
            manifest = fixture.REGISTRY_ID if self.is_runtime else REGISTRY_MANIFEST_ID
            object.__setattr__(self, "registry_manifest_id", manifest)

    @property
    def is_runtime(self) -> bool:
        return self.required_predicates == ("tests_pass",)

    @property
    def scope_digest(self) -> str:
        return sha256(
            canonical_json(
                {
                    "goal_id": str(self.goal_id),
                    "target_ref": self.target_ref,
                    "required_predicates": sorted(self.required_predicates),
                    "deploy": False,
                }
            ).encode()
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class StrategySelection:
    task_id: str
    capability_id: str
    strategy_id: str
    logical_work_id: UUID
    selection_id: UUID
    task_type: str
    agent_id: str
    agent_version: str
    agent_major_version: int
    selector_version: int
    strategy_version: int
    verification_rule_version: int
    complexity: str


def select_strategy(task: TaskProposal, plan: PlanProposal | PlanContext) -> StrategySelection:
    """Resolve an untrusted proposal through the pinned registry, never the model."""
    try:
        capability = select_capability(
            task.capability_id,
            task.task_type,
            task.strategy_proposal,
            task.timeout_seconds,
            registry_manifest_id=plan.registry_manifest_id,
            strategy_catalog_version=plan.strategy_catalog_version,
            write_requested=task.task_type in ("patch_preparation", "backend_optimization"),
        )
    except CapabilityRejected as error:
        raise PlanRejected(str(error)) from None
    family = "p06" if plan.registry_manifest_id == fixture.REGISTRY_ID else "p03"
    work = uuid5(UUID(str(plan.goal_id)), f"{family}:{plan.revision}:{task.task_id}")
    return StrategySelection(
        task_id=task.task_id,
        capability_id=task.capability_id,
        strategy_id=task.strategy_proposal,
        logical_work_id=work,
        selection_id=uuid5(work, "strategy-selection"),
        task_type=task.task_type,
        agent_id=capability.agent_id,
        agent_version=capability.agent_version,
        agent_major_version=capability.agent_major_version,
        selector_version=capability.selector_version,
        strategy_version=capability.strategy_version,
        verification_rule_version=capability.verification_rule_version,
        complexity=capability.complexity,
    )


@dataclass(frozen=True, slots=True)
class ShadowIntent:
    """Bounded preselection metadata; never serialized into a command or plan."""

    selection_id: UUID
    context_id: str
    as_of: datetime
    allowed: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ValidatedPlan:
    canonical: str
    plan_hash: str
    order: tuple[str, ...]
    selections: tuple[StrategySelection, ...]
    shadow_intents: tuple[ShadowIntent, ...] = field(default=(), compare=False, repr=False)

    @property
    def payload(self) -> dict[str, Any]:
        return dict(json.loads(self.canonical))


def topological_order(tasks: list[TaskProposal]) -> tuple[str, ...]:
    children: dict[str, list[str]] = {t.task_id: [] for t in tasks}
    if len(children) != len(tasks):
        raise PlanRejected("PLAN_DUPLICATE_TASK")
    outstanding = {}
    for task in tasks:
        deps = set(task.depends_on)
        if len(deps) != len(task.depends_on) or task.task_id in deps:
            raise PlanRejected("PLAN_INVALID_DEPENDENCY")
        for dep in deps:
            if dep not in children:
                raise PlanRejected("PLAN_INVALID_DEPENDENCY")
            children[dep].append(task.task_id)
        outstanding[task.task_id] = len(deps)
    ready = [task for task, count in outstanding.items() if count == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        current_id = heapq.heappop(ready)
        order.append(current_id)
        for child in children[current_id]:
            outstanding[child] -= 1
            if not outstanding[child]:
                heapq.heappush(ready, child)
    if len(order) != len(tasks):
        raise PlanRejected("PLAN_CYCLE")
    return tuple(order)


def _check_criterion(criterion: Criterion) -> None:
    boolean_rules = {
        "manifest_present": ("exists", "manifest_ref"),
        "artifact_hash_verified": ("equals", "manifest_ref"),
        "tests_pass": ("equals", "tests_ref"),
    }
    rule = boolean_rules.get(criterion.predicate_id)
    if rule and (
        criterion.comparison == rule[0]
        and criterion.evidence_ref == rule[1]
        and criterion.unit == "boolean"
        and criterion.expected is True
    ):
        return
    if (
        criterion.predicate_id == "benchmark_improved"
        and criterion.evidence_ref == "benchmark_ref"
        and criterion.comparison == "gte"
        and criterion.unit == "percentage_points"
        and type(criterion.expected) is float
        and 0 < criterion.expected <= 100
    ):
        return
    raise PlanRejected("PLAN_INVALID_CRITERION")


def _check_runtime_task(context: PlanContext, task: TaskProposal) -> None:
    """Only the committed single-predicate fixture can reach the sealed two-node DAG."""
    try:
        project = UUID(context.target_ref.removeprefix("fixture:"))
    except ValueError:
        raise PlanRejected("PLAN_INPUT_SCOPE") from None
    builder = task.task_id == "patch"
    if (
        not context.is_runtime
        or context.registry_manifest_id != fixture.REGISTRY_ID
        or context.criteria_version != 1
        or context.target_ref != f"fixture:{project}"
        or task.task_id not in ("patch", "verify")
        or task.capability_id != ("builder.patch" if builder else "reviewer.verify")
        or task.depends_on != ([] if builder else ["patch"])
        or task.input_refs
        != ([context.target_ref] if builder else [context.target_ref, "tests_ref"])
        or not task.required
        or task.timeout_seconds != fixture.TIMEOUT_SECONDS
        or len(task.success_criteria) != 1
        or task.success_criteria[0].predicate_id != "tests_pass"
    ):
        raise PlanRejected("PLAN_RUNTIME_SCOPE")
    _check_criterion(task.success_criteria[0])


def runtime_spec(
    *,
    context: PlanContext,
    project_id: UUID,
    task: TaskProposal,
    selection: StrategySelection,
    attempt_id: UUID,
    fence: int,
    task_version: int,
    deadline: datetime,
    image_digest: str,
    patch_digest: str | None = None,
) -> fixture.RunTaskSpec:
    """Re-resolve the persisted strategy and scope, never a runner/model-supplied profile."""
    _check_runtime_task(context, task)
    if (
        context.target_ref != f"fixture:{project_id}"
        or selection != select_strategy(task, context)
        or type(attempt_id) is not UUID
        or type(deadline) is not datetime
    ):
        raise PlanRejected("PLAN_RUNTIME_SELECTION")
    profile = RUNTIME_REGISTRY[task.capability_id]
    spec = fixture.fixture_spec(
        "Builder" if task.task_id == "patch" else "Reviewer",
        image_digest,
        project_id=project_id,
        goal_id=context.goal_id,
        attempt_id=attempt_id,
        plan_revision=context.revision,
        task_version=task_version,
        fence=fence,
        deadline=deadline,
    )
    if (
        spec.patch_digest != patch_digest
        or spec.scope_digest != context.scope_digest
        or spec.logical_work_id != selection.logical_work_id
        or spec.selection_id != selection.selection_id
        or spec.strategy_id != selection.strategy_id
        or spec.strategy_version != selection.strategy_version
        or spec.agent_version != selection.agent_version
        or spec.verification_rule_version != selection.verification_rule_version
        or spec.role != profile.role
        or spec.max_turns != profile.max_turns
        or frozenset(spec.allowed_tool_ids) != profile.allowed_tool_ids
        or spec.input_refs != tuple(task.input_refs)
    ):
        raise PlanRejected("PLAN_RUNTIME_BINDING")
    try:
        spec.validate()
    except ValueError:
        raise PlanRejected("PLAN_RUNTIME_INVALID") from None
    return spec


def validate_plan(
    payload: object,
    context: PlanContext,
    *,
    capture_shadow: bool = False,
    shadow_as_of: datetime | None = None,
    stored: bool = False,
) -> ValidatedPlan:
    """stored=True rechecks a plan that is already ACTIVE; it keeps that plan's rules."""
    try:
        plan = PlanProposal.model_validate(payload)
    except ValidationError:
        raise PlanRejected("PLAN_INVALID_SHAPE") from None
    if (
        plan.goal_id != str(context.goal_id)
        or plan.revision != context.revision
        or plan.scope_digest != context.scope_digest
        or plan.criteria_version != context.criteria_version
        or plan.registry_manifest_id != context.registry_manifest_id
        or plan.strategy_catalog_version != context.strategy_catalog_version
    ):
        raise PlanRejected("PLAN_SCOPE_MISMATCH")
    if sum(task.timeout_seconds for task in plan.tasks) > 3_600:
        raise PlanRejected("PLAN_RESOURCE_LIMIT")
    order = topological_order(plan.tasks)
    if (
        "tests_pass" in context.required_predicates
        or plan.registry_manifest_id == fixture.REGISTRY_ID
    ):
        if order != ("patch", "verify"):
            raise PlanRejected("PLAN_RUNTIME_SCOPE")
        for task in plan.tasks:
            _check_runtime_task(context, task)
    table = {task.task_id: task for task in plan.tasks}
    required_criteria: set[str] = set()
    selections = []
    shadow_intents = []
    for task_id in order:
        task = table[task_id]
        if len(set(task.input_refs)) != len(task.input_refs):
            raise PlanRejected("PLAN_INPUT_SCOPE")
        # An optional task may fail without failing the goal, but a dependent
        # never becomes ready without verified parents. A required child of an
        # optional parent would make that parent silently required. A plan
        # activated before this rule keeps running as it was accepted.
        if not stored and task.required and any(not table[up].required for up in task.depends_on):
            raise PlanRejected("PLAN_OPTIONAL_DEPENDENCY")
        allowed_refs = {context.target_ref}
        for upstream in task.depends_on:
            allowed_refs.update(c.evidence_ref for c in table[upstream].success_criteria)
        if set(task.input_refs) - allowed_refs:
            raise PlanRejected("PLAN_INPUT_SCOPE")
        allowed: tuple[str, ...] = ()
        as_of = None
        if capture_shadow:
            registry = (
                RUNTIME_REGISTRY if plan.registry_manifest_id == fixture.REGISTRY_ID else REGISTRY
            )
            candidate = registry.get(task.capability_id)
            if candidate is not None:
                allowed = tuple(sorted(candidate.strategies))
                as_of = shadow_as_of or datetime.now(UTC)
        selected = select_strategy(task, plan)
        if as_of is not None and allowed:
            shadow_intents.append(
                ShadowIntent(selected.selection_id, f"context_{uuid4().hex}", as_of, allowed)
            )
        for criterion in task.success_criteria:
            _check_criterion(criterion)
            if task.required:
                required_criteria.add(criterion.predicate_id)
        selections.append(selected)
    if not set(context.required_predicates) <= required_criteria:
        raise PlanRejected("PLAN_REQUIRED_CRITERIA")
    canonical = canonical_json(plan.model_dump(mode="json"))
    return ValidatedPlan(
        canonical,
        sha256(canonical.encode()).hexdigest(),
        order,
        tuple(selections),
        tuple(shadow_intents),
    )
