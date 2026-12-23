import hashlib
import re
from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from buddy.audit.repository import append_audit
from buddy.conversation.routes import BODY_ERRORS, body, json_document, missing
from buddy.conversation.service import fixture_targets, require_owner
from buddy.gateway.errors import ErrorBody
from buddy.gateway.limits import RequestRejected
from buddy.goals.fixture_policy import FIXTURE_CRITERIA, fixture_goal_error
from buddy.goals.repository import AdmissionFull, CommitConflict, DraftNotFound, GoalsRepository
from buddy.goals.schemas import (
    CommitGoal,
    Goal,
    GoalCommitOptions,
    GoalPlan,
    GoalReceipt,
    GoalsPage,
    GoalTasksPage,
)
from buddy.identity.repository import ScopeDenied
from buddy.model_gateway.service import ModelGateway
from buddy.module_events.progress import publish_goal_progress
from buddy.plans.generation import PASSING_FAULTS
from buddy.plans.repository import PlanRepository
from buddy.plans.service import Planner
from buddy.plans.validation import PlanRejected
from common.actor import Actor

KEY_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


async def require_scoped_goal(
    conn: AsyncConnection, actor: Actor, project_id: UUID, goal_id: UUID
) -> Goal:
    try:
        await require_owner(conn, actor, project_id)
    except ScopeDenied as error:
        raise missing() from error
    goal = await GoalsRepository(conn).get(project_id, actor.id, goal_id)
    if goal is None:
        raise missing()
    return goal


def _require_plannable(goal: Goal) -> None:
    """Only a committed goal that no workflow has taken over gets a fixture plan."""
    if goal.status != "COMMITTED":
        raise RequestRejected(
            409, "PLAN_GOAL_STATE", "This goal is no longer waiting for a fixture plan."
        )


def install_goals(
    router: APIRouter,
    engine: AsyncEngine,
    current_actor: Callable[..., object],
    model: ModelGateway,
    *,
    start_workflow: bool,
    allow_isolated_goals: bool | None = None,
) -> None:
    planner = Planner(engine, gateway=model)

    if allow_isolated_goals is not None:

        @router.get("/goal-commit-options", responses={422: {"model": ErrorBody}})
        async def commit_options(
            project_id: UUID,
            actor: Annotated[Actor, Depends(current_actor)],
        ) -> GoalCommitOptions:
            try:
                async with engine.connect() as conn:
                    await require_owner(conn, actor, project_id)
                    targets = sorted(await fixture_targets(conn, project_id))
            except ScopeDenied as error:
                raise missing() from error
            return GoalCommitOptions(
                project_id=project_id,
                intent="review_repository",
                targets=targets,
                criteria=[
                    criterion
                    for criterion in FIXTURE_CRITERIA
                    if allow_isolated_goals or criterion != "tests_pass"
                ],
            )

    @router.post(
        "/goals",
        status_code=202,
        responses={**BODY_ERRORS, 409: {"model": ErrorBody}},
        openapi_extra={
            **json_document(CommitGoal),
            "parameters": [
                {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "string", "maxLength": 128},
                }
            ],
        },
    )
    async def commit(
        request: Request, actor: Annotated[Actor, Depends(current_actor)]
    ) -> GoalReceipt:
        keys = request.headers.getlist("idempotency-key")
        if len(keys) != 1 or KEY_PATTERN.fullmatch(keys[0]) is None:
            raise RequestRejected(
                422, "IDEMPOTENCY_KEY_REQUIRED", "Provide one valid idempotency key."
            )
        command = await body(request, CommitGoal)
        digest = hashlib.sha256(command.model_dump_json().encode()).hexdigest()
        try:
            async with engine.begin() as conn:
                await require_owner(conn, actor, command.project_id)
                goal_id, created = await GoalsRepository(conn).commit(
                    command=command,
                    actor_id=actor.id,
                    key=keys[0],
                    digest=digest,
                    allow_isolated_goals=allow_isolated_goals,
                )
                if created:
                    if start_workflow:
                        from buddy.module_events.postgres import append_start

                        await append_start(conn, goal_id)
                    await append_audit(
                        conn,
                        UUID(request.state.request_id),
                        "goal_committed",
                        "allowed",
                        actor_id=actor.id,
                        project_id=command.project_id,
                        target_id=goal_id,
                    )
                receipt = GoalReceipt(goal_id=goal_id)
            if created and start_workflow:
                publish_goal_progress(request.app.state.progress, goal_id, 1)
            return receipt
        except (ScopeDenied, DraftNotFound) as error:
            raise missing() from error
        except AdmissionFull as error:
            raise RequestRejected(
                429, "GOAL_ADMISSION_FULL", "This project's outstanding goal limit was reached."
            ) from error
        except CommitConflict as error:
            code = str(error)
            message = {
                "GOAL_INTENT_UNSUPPORTED": "Only repository review can run in this fixture.",
                "GOAL_TARGET_UNAVAILABLE": "Choose a repository mapped to this project.",
                "GOAL_CRITERIA_UNSUPPORTED": "Choose supported acceptance criteria.",
                "GOAL_RUNTIME_UNAVAILABLE": "This fixture cannot run the selected acceptance tests.",
            }.get(code, "Goal commit conflicts with current state.")
            raise RequestRejected(409, code, message) from error

    @router.get("/goals")
    async def list_goals(
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: UUID | None = None,
    ) -> GoalsPage:
        try:
            async with engine.connect() as conn:
                await require_owner(conn, actor, project_id)
                items = await GoalsRepository(conn).list(project_id, actor.id, limit + 1, cursor)
                return GoalsPage(
                    items=items[:limit],
                    next_cursor=items[limit - 1].id if len(items) > limit else None,
                )
        except ScopeDenied as error:
            raise missing() from error

    @router.get("/goals/{goal_id}")
    async def get_goal(
        goal_id: UUID, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> Goal:
        async with engine.connect() as conn:
            return await require_scoped_goal(conn, actor, project_id, goal_id)

    async def plan_goal(
        goal_id: UUID,
        project_id: UUID,
        request: Request,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> GoalPlan:
        async with engine.connect() as conn:
            goal = await require_scoped_goal(conn, actor, project_id, goal_id)
            latest = await PlanRepository(conn).latest(project_id, goal_id)
            if latest is not None:
                return GoalPlan.model_validate(latest)
            targets = await fixture_targets(conn, project_id)
        _require_plannable(goal)
        # The same fixture rules as goal commit; this route never needs a runtime.
        unplannable = fixture_goal_error(
            goal.intent, goal.target, goal.criteria, targets=targets, allow_isolated_goals=True
        )
        if unplannable == "GOAL_CRITERIA_UNSUPPORTED":
            raise RequestRejected(
                409,
                "PLAN_CRITERIA_UNSUPPORTED",
                "Goal criteria do not map to the local predicate registry.",
            )
        if unplannable is not None:
            raise RequestRejected(
                409, "PLAN_SCOPE_UNAVAILABLE", "No local planning fixture applies to this goal."
            )
        predicates = tuple(
            dict.fromkeys(
                predicate
                for criterion in goal.criteria
                for predicate in FIXTURE_CRITERIA[criterion]
            )
        )
        try:
            validated = await planner.generate(
                project_id=project_id,
                goal_id=goal_id,
                revision=1,
                target_ref=f"fixture:{project_id}",
                required_predicates=predicates,
            )
        except PlanRejected as error:
            if error.code in PASSING_FAULTS:
                # Nothing is stored, so the owner may simply ask again.
                raise RequestRejected(503, error.code, "Planning is unavailable now.") from error
            raise RequestRejected(422, error.code, "No valid plan was produced.") from error
        async with engine.begin() as conn:
            await GoalsRepository(conn).lock(project_id, actor.id)
            goal = await require_scoped_goal(conn, actor, project_id, goal_id)
            plans = PlanRepository(conn)
            latest = await plans.latest(project_id, goal_id)
            if latest is not None:
                return GoalPlan.model_validate(latest)
            # The goal may have moved on while the model ran without a lock.
            _require_plannable(goal)
            await plans.append(project_id, goal_id, validated)
            await append_audit(
                conn,
                UUID(request.state.request_id),
                "goal_plan_validated",
                "allowed",
                actor_id=actor.id,
                project_id=project_id,
                target_id=goal_id,
            )
            latest = await plans.latest(project_id, goal_id)
            assert latest is not None
            return GoalPlan.model_validate(latest)

    if not start_workflow:
        router.add_api_route(
            "/goals/{goal_id}/plan",
            plan_goal,
            methods=["POST"],
            responses={
                409: {"model": ErrorBody},
                422: {"model": ErrorBody},
                503: {"model": ErrorBody},
            },
        )

    @router.get("/goals/{goal_id}/tasks")
    async def get_tasks(
        goal_id: UUID, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> GoalTasksPage:
        async with engine.connect() as conn:
            await require_scoped_goal(conn, actor, project_id, goal_id)
            latest = await PlanRepository(conn).latest(project_id, goal_id)
        if latest is None:
            return GoalTasksPage(items=[], plan_revision=None, plan_hash=None)
        snapshot = GoalPlan.model_validate(latest)
        return GoalTasksPage(
            items=snapshot.payload.tasks,
            plan_revision=snapshot.revision,
            plan_hash=snapshot.plan_hash,
        )
