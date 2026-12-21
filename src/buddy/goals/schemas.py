from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from buddy.conversation.schemas import DraftConstraints, Intent, StrictDTO, Target
from buddy.plans.validation import PlanProposal, TaskProposal


class CommitGoal(StrictDTO):
    project_id: UUID
    draft_id: UUID
    expected_version: Annotated[int, Field(ge=1, le=1_000_000)]


class GoalCommitOptions(StrictDTO):
    project_id: UUID
    intent: Literal["review_repository"]
    targets: list[Target]
    criteria: list[str]


class GoalReceipt(StrictDTO):
    goal_id: UUID


class Goal(StrictDTO):
    id: UUID
    project_id: UUID
    actor_id: UUID
    draft_id: UUID
    draft_version: int
    draft_digest: str
    source_suggestion_id: UUID | None
    source_ref: UUID | None
    intent: Intent
    target: Target | None
    criteria: list[str]
    constraints: DraftConstraints
    status: str
    version: int
    created_at: datetime


class GoalsPage(StrictDTO):
    items: list[Goal]
    next_cursor: UUID | None


PlanHash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
PlanRevision = Annotated[int, Field(ge=1, le=3)]


class GoalPlan(StrictDTO):
    revision: PlanRevision
    plan_hash: PlanHash
    status: Literal["DRAFT", "VALIDATED", "ACTIVE", "SUPERSEDED"]
    payload: PlanProposal


class GoalTasksPage(StrictDTO):
    items: Annotated[list[TaskProposal], Field(max_length=30)]
    plan_revision: PlanRevision | None
    plan_hash: PlanHash | None
