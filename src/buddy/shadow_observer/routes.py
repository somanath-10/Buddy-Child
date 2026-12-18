"""Read-only owner projection of shadow diagnostics after verified execution."""

import json
from collections.abc import Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.conversation.routes import missing
from buddy.conversation.schemas import StrictDTO
from buddy.conversation.service import require_owner
from buddy.gateway.errors import ErrorBody
from buddy.goals.repository import GoalsRepository
from buddy.identity.repository import ScopeDenied
from common.actor import Actor
from common.advice import StrategyId


class ShadowObservation(StrictDTO):
    context_id: Annotated[str, Field(pattern=r"^context_[0-9a-f]{32}$")]
    as_of: AwareDatetime
    selected_at: AwareDatetime
    actual_strategy_id: StrategyId
    actual_outcome_id: UUID
    actual_label: Literal["success", "failure", "unknown", "denied", "cancelled"]
    status: Literal[
        "PENDING", "ADVICE", "ABSTAIN", "TIMEOUT", "UNAVAILABLE", "INVALID", "CIRCUIT_OPEN"
    ]
    observed_at: AwareDatetime | None
    latency_ms: Annotated[int, Field(ge=0, le=30000)] | None
    snapshot_available_at: AwareDatetime | None
    timing: Literal["pending", "unavailable", "late", "prior_snapshot"]
    prospective_eligible: bool
    advice: dict[str, object] | None


class GoalLearningSummary(StrictDTO):
    goal_id: UUID
    status: Annotated[str, Field(pattern=r"^[A-Z_]{1,32}$")]
    observations: Annotated[list[ShadowObservation], Field(max_length=90)]


def install_learning_summary(
    router: APIRouter,
    engine: AsyncEngine,
    current_actor: Callable[..., object],
    *,
    canonical_alias: bool = False,
) -> None:
    @router.get("/goals/{goal_id}/learning", responses={422: {"model": ErrorBody}})
    async def summary(
        goal_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> GoalLearningSummary:
        async with engine.begin() as conn:
            await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            try:
                await require_owner(conn, actor, project_id)
            except ScopeDenied as error:
                raise missing() from error
            goal = await GoalsRepository(conn).get(project_id, actor.id, goal_id)
            if goal is None:
                raise missing()
            observations = (
                await conn.scalars(
                    text("SELECT * FROM shadow.owner_records(:project,:actor,:goal)"),
                    {"project": project_id, "actor": actor.id, "goal": goal_id},
                )
            ).all()
            return GoalLearningSummary(
                goal_id=goal_id,
                status=goal.status,
                observations=[
                    ShadowObservation.model_validate_json(json.dumps(row)) for row in observations
                ],
            )

    if canonical_alias:
        router.add_api_route(
            "/goals/{goal_id}/learning-summary",
            summary,
            methods=["GET"],
            response_model=GoalLearningSummary,
            responses={422: {"model": ErrorBody}},
        )
