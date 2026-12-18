import re
from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.conversation.routes import BODY_ERRORS, body, json_document, missing
from buddy.conversation.service import require_owner
from buddy.gateway.errors import ErrorBody
from buddy.gateway.limits import RequestRejected
from buddy.goals.repository import GoalsRepository
from buddy.identity.repository import ScopeDenied
from buddy.owner_decisions.repository import DecisionConflict, owner_questions, record_answer
from buddy.owner_decisions.schemas import AnswerCommand, AnswerReceipt, Question, QuestionsPage
from common.actor import Actor


def install_questions(
    router: APIRouter, engine: AsyncEngine, current_actor: Callable[..., object]
) -> None:
    @router.get("/goals/{goal_id}/questions")
    async def list_questions(
        goal_id: UUID, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> QuestionsPage:
        try:
            async with engine.connect() as conn:
                await require_owner(conn, actor, project_id)
                if await GoalsRepository(conn).get(project_id, actor.id, goal_id) is None:
                    raise missing()
                items = await owner_questions(
                    conn, project_id=project_id, actor_id=actor.id, goal_id=goal_id
                )
                return QuestionsPage(items=items)
        except ScopeDenied as error:
            raise missing() from error

    @router.get("/questions/{question_id}")
    async def get_question(
        question_id: UUID, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> Question:
        try:
            async with engine.connect() as conn:
                await require_owner(conn, actor, project_id)
                (question,) = await owner_questions(
                    conn, project_id=project_id, actor_id=actor.id, question_id=question_id
                )
                return question
        except ScopeDenied as error:
            raise missing() from error

    @router.post(
        "/questions/{question_id}/answer",
        status_code=202,
        responses={**BODY_ERRORS, 409: {"model": ErrorBody}, 410: {"model": ErrorBody}},
        openapi_extra={
            **json_document(AnswerCommand),
            "parameters": [
                {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "string", "maxLength": 100},
                }
            ],
        },
    )
    async def answer_question(
        question_id: UUID,
        project_id: UUID,
        request: Request,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> AnswerReceipt:
        keys = request.headers.getlist("idempotency-key")
        if len(keys) != 1 or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", keys[0]) is None:
            raise RequestRejected(
                422, "IDEMPOTENCY_KEY_REQUIRED", "Provide one valid idempotency key."
            )
        command = await body(request, AnswerCommand)
        try:
            async with engine.begin() as conn:
                await require_owner(conn, actor, project_id)
                receipt = await record_answer(
                    conn,
                    project_id=project_id,
                    actor_id=actor.id,
                    question_id=question_id,
                    command=command,
                    key=keys[0],
                    trace_id=UUID(request.state.request_id),
                )
        except ScopeDenied as error:
            raise missing() from error
        except DecisionConflict as error:
            raise RequestRejected(
                409, "QUESTION_CONFLICT", "Answer conflicts with current question."
            ) from error
        if receipt is None:
            raise RequestRejected(410, "QUESTION_EXPIRED", "The question has expired.")
        return receipt
