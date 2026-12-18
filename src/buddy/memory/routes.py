from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.context.service import Context, ContextQuery, assemble
from buddy.conversation.routes import BODY_ERRORS, body, json_document, missing
from buddy.gateway.errors import ErrorBody
from buddy.gateway.limits import RequestRejected
from buddy.goals.repository import GoalsRepository
from buddy.identity.repository import ScopeDenied
from buddy.memory.repository import FactMissing, MemoryConflict, MemoryRepository
from buddy.memory.schemas import Correction, Erasure, Evidence, Fact, FactPage, Instruction, Version
from common.actor import Actor

PROJECT = "/projects/{project_id}"
FACTS = PROJECT + "/facts"
ITEM = FACTS + "/{fact_id}"
ERRORS: dict[int | str, dict[str, object]] = {**BODY_ERRORS, 409: {"model": ErrorBody}}


def install_memory(
    router: APIRouter, engine: AsyncEngine, current_actor: Callable[..., object]
) -> None:
    @asynccontextmanager
    async def scoped(
        actor: Actor, project_id: UUID, *, write: bool = False
    ) -> AsyncIterator[MemoryRepository]:
        try:
            async with engine.begin() as conn:
                yield await MemoryRepository.scoped(conn, actor, project_id, lock=write)
        except (ScopeDenied, FactMissing) as error:
            raise missing() from error
        except MemoryConflict as error:
            raise RequestRejected(
                409, "MEMORY_CONFLICT", "Check the version, confirmation and memory limit."
            ) from error

    @router.get(FACTS, responses=ERRORS)
    async def list_facts(
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        cursor: UUID | None = None,
    ) -> FactPage:
        async with scoped(actor, project_id) as memory:
            results = [f for f in await memory.current() if cursor is None or f.id > cursor]
            return FactPage(
                items=results[:limit],
                next_cursor=results[limit - 1].id if len(results) > limit else None,
            )

    @router.post(FACTS, status_code=201, responses=ERRORS, openapi_extra=json_document(Evidence))
    async def create_evidence(
        project_id: UUID, request: Request, actor: Annotated[Actor, Depends(current_actor)]
    ) -> Fact:
        command = await body(request, Evidence)
        async with scoped(actor, project_id, write=True) as memory:
            return await memory.create(UUID(request.state.request_id), command)

    @router.post(
        FACTS + "/instructions",
        status_code=201,
        responses=ERRORS,
        openapi_extra=json_document(Instruction),
    )
    async def confirm_instruction(
        project_id: UUID, request: Request, actor: Annotated[Actor, Depends(current_actor)]
    ) -> Fact:
        command = await body(request, Instruction)
        async with scoped(actor, project_id, write=True) as memory:
            return await memory.create(UUID(request.state.request_id), command)

    @router.post(FACTS + "/cleanup", responses=ERRORS)
    async def cleanup_facts(
        project_id: UUID, request: Request, actor: Annotated[Actor, Depends(current_actor)]
    ) -> Erasure:
        async with scoped(actor, project_id, write=True) as memory:
            count = await memory.cleanup(UUID(request.state.request_id))
            return Erasure(versions_erased=count)

    @router.get(ITEM, responses=ERRORS)
    async def get_fact(
        project_id: UUID,
        fact_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
        version: Version | None = None,
    ) -> Fact:
        async with scoped(actor, project_id) as memory:
            return await memory.get(fact_id, version)

    @router.put(ITEM, responses=ERRORS, openapi_extra=json_document(Correction))
    async def correct_fact(
        project_id: UUID,
        fact_id: UUID,
        request: Request,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> Fact:
        command = await body(request, Correction)
        async with scoped(actor, project_id, write=True) as memory:
            return await memory.correct(UUID(request.state.request_id), fact_id, command)

    @router.delete(ITEM, responses=ERRORS)
    async def erase_fact(
        project_id: UUID,
        fact_id: UUID,
        expected_version: Version,
        request: Request,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> Erasure:
        async with scoped(actor, project_id, write=True) as memory:
            count = await memory.erase(UUID(request.state.request_id), fact_id, expected_version)
            return Erasure(versions_erased=count)

    @router.post(PROJECT + "/context", responses=ERRORS, openapi_extra=json_document(ContextQuery))
    async def retrieve_context(
        project_id: UUID, request: Request, actor: Annotated[Actor, Depends(current_actor)]
    ) -> Context:
        command = await body(request, ContextQuery)
        async with scoped(actor, project_id) as memory:
            constraints: dict[str, object] = {"deploy": False}
            if command.goal_id is not None:
                goal = await GoalsRepository(memory.conn).get(project_id, actor.id, command.goal_id)
                if goal is None:
                    raise missing()
                constraints.update(
                    **goal.constraints.model_dump(),
                    target=goal.target,
                    intent=goal.intent,
                    criteria=goal.criteria,
                )
            return assemble(await memory.current(), command, constraints)
