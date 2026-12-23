"""Scoped, read-only owner console projections and idempotent notification READ."""

import json
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from buddy.conversation.routes import missing
from buddy.conversation.schemas import StrictDTO
from buddy.conversation.service import require_owner
from buddy.gateway.errors import ErrorBody
from buddy.goals.repository import GoalsRepository
from buddy.identity.repository import ScopeDenied
from buddy.plans.repository import PlanRepository
from common.actor import Actor

Limit = Annotated[int, Query(ge=1, le=100)]
Channel = Literal["in_app", "phone_push", "messaging"]


class TimelineTask(StrictDTO):
    task_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")]
    status: Annotated[str, Field(pattern=r"^[A-Z_]{1,32}$")]
    required: bool
    attempt_count: Annotated[int, Field(ge=0)]
    last_attempt_at: AwareDatetime | None


class GoalTimeline(StrictDTO):
    goal_id: UUID
    plan_revision: int | None
    items: list[TimelineTask]


class AuditItem(StrictDTO):
    id: UUID
    goal_id: UUID
    event: Literal[
        "goal_state_changed",
        "goal_plan_validated",
        "goal_replanned_fixture",
        "goal_finalization_unconfirmed",
        "goal_limit_reached",
    ]
    result: Literal["allowed", "denied", "quarantined"]
    occurred_at: AwareDatetime


class AuditPage(StrictDTO):
    items: list[AuditItem]
    next_cursor: UUID | None


class Delivery(StrictDTO):
    channel: Channel
    state: Literal["PENDING", "DISPATCHING", "SENT", "READ", "RETRY_WAIT", "FAILED"]
    attempts: Annotated[int, Field(ge=0, le=100)]
    error_code: Literal["OFFLINE", "STALE_RECIPIENT", "STALE_SUBJECT", "EXHAUSTED"] | None
    updated_at: AwareDatetime


class Notification(StrictDTO):
    schema_version: Literal[2]
    notification_id: UUID
    project_id: UUID
    owner_recipient_ref: UUID
    subject_kind: Literal["owner_question", "action_approval", "completion", "failure", "progress"]
    subject_ref: UUID
    subject_version: Annotated[int, Field(ge=1, le=1000000)]
    template_id: Literal[
        "owner_question", "action_approval", "goal_completed", "goal_failed", "goal_progress"
    ]
    priority: Literal["P0", "P1", "P2"]
    channels: Annotated[list[Channel], Field(min_length=1, max_length=3)]
    goal_id: UUID
    goal_status: Annotated[str, Field(pattern=r"^[A-Z_]{1,32}$")]
    created_at: AwareDatetime
    read_at: AwareDatetime | None
    deliveries: Annotated[list[Delivery], Field(max_length=3)]


class NotificationPage(StrictDTO):
    items: list[Notification]
    next_cursor: UUID | None


async def _owner(conn: AsyncConnection, actor: Actor, project_id: UUID) -> None:
    try:
        await require_owner(conn, actor, project_id)
    except ScopeDenied as error:
        raise missing() from error


def install_console_routes(
    router: APIRouter, engine: AsyncEngine, current_actor: Callable[..., object]
) -> None:
    errors: dict[int | str, dict[str, Any]] = {422: {"model": ErrorBody}}

    @router.get("/goals/{goal_id}/timeline", responses=errors)
    async def timeline(
        goal_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
        revision: Annotated[int | None, Query(ge=1, le=3)] = None,
    ) -> GoalTimeline:
        async with engine.begin() as conn:
            await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            await _owner(conn, actor, project_id)
            if await GoalsRepository(conn).get(project_id, actor.id, goal_id) is None:
                raise missing()
            latest = await PlanRepository(conn).latest(project_id, goal_id)
            selected = revision if revision is not None else latest["revision"] if latest else None
            if selected is None:
                return GoalTimeline(goal_id=goal_id, plan_revision=None, items=[])
            rows = await conn.execute(
                text("""
                    SELECT t.task_id,t.status,t.required,count(a.id) AS attempt_count,
                           max(GREATEST(a.started_at,a.heartbeat_at,a.ended_at)) AS last_attempt_at
                    FROM tasks.tasks t
                    LEFT JOIN tasks.task_attempts a USING(project_id,goal_id,revision,task_id)
                    WHERE t.project_id=:project AND t.goal_id=:goal AND t.revision=:revision
                    GROUP BY t.task_id,t.status,t.required ORDER BY t.task_id LIMIT 100
                """),
                {"project": project_id, "goal": goal_id, "revision": selected},
            )
            items = [TimelineTask.model_validate(dict(row)) for row in rows.mappings()]
            if revision is not None and not items:
                raise missing()
            return GoalTimeline(goal_id=goal_id, plan_revision=selected, items=items)

    @router.get("/audit", responses=errors)
    async def audit(
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
        after: UUID | None = None,
        limit: Limit = 20,
    ) -> AuditPage:
        async with engine.begin() as conn:
            await _owner(conn, actor, project_id)
            rows = await conn.execute(
                text("SELECT * FROM audit.owner_goal_page(:project,:actor,:after,:limit)"),
                {"project": project_id, "actor": actor.id, "after": after, "limit": limit + 1},
            )
            items = [AuditItem.model_validate(dict(row)) for row in rows.mappings()]
            return AuditPage(
                items=items[:limit], next_cursor=items[limit - 1].id if len(items) > limit else None
            )

    @router.get("/notifications", responses=errors)
    async def notifications(
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
        after: UUID | None = None,
        limit: Limit = 20,
    ) -> NotificationPage:
        async with engine.begin() as conn:
            await _owner(conn, actor, project_id)
            rows = (
                await conn.scalars(
                    text("SELECT * FROM notifier.owner_page(:project,:actor,:after,:limit)"),
                    {"project": project_id, "actor": actor.id, "after": after, "limit": limit + 1},
                )
            ).all()
            items = [Notification.model_validate_json(json.dumps(row)) for row in rows]
            return NotificationPage(
                items=items[:limit],
                next_cursor=items[limit - 1].notification_id if len(items) > limit else None,
            )

    @router.post("/notifications/{notification_id}/read", responses=errors)
    async def read_notification(
        notification_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> Notification:
        async with engine.begin() as conn:
            await _owner(conn, actor, project_id)
            row = await conn.scalar(
                text("SELECT notifier.owner_read(:project,:actor,:id)"),
                {"project": project_id, "actor": actor.id, "id": notification_id},
            )
            if row is None:
                raise missing()
            return Notification.model_validate_json(json.dumps(row))
