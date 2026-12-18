from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.audit.repository import append_audit
from buddy.conversation.routes import BODY_ERRORS, body, json_document, missing
from buddy.conversation.schemas import StrictDTO
from buddy.gateway.errors import ErrorBody
from buddy.gateway.limits import RequestRejected
from buddy.goals.repository import GoalsRepository
from buddy.goals.routes import require_scoped_goal
from buddy.module_events.progress import publish_goal_progress
from buddy.plans.repository import PlanRepository
from common.actor import Actor


class CancelCommand(StrictDTO):
    expected_version: Annotated[int, Field(ge=1, le=1_000_000)]


class CancellationReceipt(StrictDTO):
    goal_id: UUID
    status: Literal["CANCEL_REQUESTED"] = "CANCEL_REQUESTED"
    version: int


class GoalWorkflowProjection(StrictDTO):
    goal_id: UUID
    workflow_key: str
    status: str
    version: int
    plan_revision: int | None
    plan_hash: str | None
    task_states: dict[str, int]
    updated_at: datetime


def install_workflow_routes(
    router: APIRouter, engine: AsyncEngine, current_actor: Callable[..., object]
) -> None:
    @router.get("/goals/{goal_id}/workflow", responses={422: {"model": ErrorBody}})
    async def snapshot(
        goal_id: UUID, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> GoalWorkflowProjection:
        async with engine.connect() as conn, conn.begin():
            await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            goal = await require_scoped_goal(conn, actor, project_id, goal_id)
            latest = await PlanRepository(conn).latest(project_id, goal_id)
            revision = latest["revision"] if latest else None
            states: dict[str, int] = {}
            if revision is not None:
                rows = await conn.execute(
                    text("""
                    SELECT status,count(*) FROM tasks.tasks
                    WHERE project_id=:project AND goal_id=:goal AND revision=:revision
                    GROUP BY status ORDER BY status
                    """),
                    {"project": project_id, "goal": goal_id, "revision": revision},
                )
                states = {row[0]: row[1] for row in rows}
            updated_at = await conn.scalar(
                text("""
                SELECT GREATEST(g.updated_at, (
                    SELECT max(GREATEST(a.heartbeat_at, a.ended_at))
                    FROM tasks.task_attempts a
                    WHERE a.project_id=g.project_id AND a.goal_id=g.id AND a.revision=:revision
                ))
                FROM goals.goals g WHERE g.id=:goal AND g.project_id=:project AND g.actor_id=:actor
                """),
                {"revision": revision, "goal": goal_id, "project": project_id, "actor": actor.id},
            )
            if not isinstance(updated_at, datetime):
                raise missing()
        return GoalWorkflowProjection(
            goal_id=goal.id,
            workflow_key=f"goal:{goal.id}",
            status=goal.status,
            version=goal.version,
            plan_revision=revision,
            plan_hash=latest["plan_hash"] if latest else None,
            task_states=states,
            updated_at=updated_at,
        )

    @router.post(
        "/goals/{goal_id}/cancel",
        status_code=202,
        responses={**BODY_ERRORS, 409: {"model": ErrorBody}},
        openapi_extra=json_document(CancelCommand),
    )
    async def cancel(
        goal_id: UUID,
        project_id: UUID,
        request: Request,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> CancellationReceipt:
        from buddy.module_events.postgres import append_signal

        command = await body(request, CancelCommand)
        async with engine.begin() as conn:
            await GoalsRepository(conn).lock(project_id, actor.id)
            goal = await require_scoped_goal(conn, actor, project_id, goal_id)
            version = await conn.scalar(
                text("SELECT goals.request_cancel(:project,:actor,:goal,:expected)"),
                {
                    "project": project_id,
                    "actor": actor.id,
                    "goal": goal_id,
                    "expected": command.expected_version,
                },
            )
            if not isinstance(version, int):
                raise RequestRejected(
                    409, "CANCEL_CONFLICT", "Goal version or state prevents cancellation."
                )
            if goal.status != "CANCEL_REQUESTED":
                await append_signal(conn, goal_id, "cancel", goal_id)
                await append_audit(
                    conn,
                    UUID(request.state.request_id),
                    "goal_cancel_requested",
                    "allowed",
                    actor_id=actor.id,
                    project_id=project_id,
                    target_id=goal_id,
                )
            receipt = CancellationReceipt(goal_id=goal_id, version=version)
        if goal.status != "CANCEL_REQUESTED":
            publish_goal_progress(request.app.state.progress, goal_id, version)
        return receipt
