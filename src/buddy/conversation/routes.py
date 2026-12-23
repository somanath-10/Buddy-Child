import re
from collections.abc import Callable
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.audit.repository import append_audit
from buddy.conversation.repository import ConversationRepository
from buddy.conversation.schemas import (
    ConversationCommand,
    ConversationSummary,
    DraftCommand,
    DraftEdit,
    DraftPage,
    IntentDraft,
    MessageCommand,
)
from buddy.conversation.service import (
    ConversationNotFound,
    ConversationService,
    DraftRequestConflict,
    DraftRequestPending,
    confirm_candidate_scope,
    fixture_targets,
    require_owner,
)
from buddy.gateway.errors import ErrorBody
from buddy.gateway.limits import RequestRejected, parse_json_body
from buddy.identity.repository import ScopeDenied
from buddy.model_gateway.service import CAPACITY_BUSY, GatewayError, ModelGateway
from common.actor import Actor


async def body[T: BaseModel](request: Request, schema: type[T]) -> T:
    return await parse_json_body(request, schema)


BODY_ERRORS: dict[int | str, dict[str, object]] = {
    code: {"model": ErrorBody} for code in (400, 408, 413, 415, 422)
}


def json_document(schema: type[BaseModel]) -> dict[str, object]:
    spec = schema.model_json_schema()
    definitions = spec.pop("$defs", {})

    def inline(node: object) -> object:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                return inline(definitions[ref.removeprefix("#/$defs/")])
            return {key: inline(value) for key, value in node.items()}
        if isinstance(node, list):
            return [inline(value) for value in node]
        return node

    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": inline(spec)}},
        }
    }


def missing() -> RequestRejected:
    return RequestRejected(404, "NOT_FOUND", "Resource not found.")


DRAFT_KEY_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
DRAFT_KEY_PARAMETER = {
    "name": "Idempotency-Key",
    "in": "header",
    "required": False,
    "schema": {
        "type": "string",
        "maxLength": 128,
        "pattern": "^" + DRAFT_KEY_PATTERN.pattern + "$",
    },
}


def draft_key(request: Request) -> str | None:
    keys = request.headers.getlist("idempotency-key")
    if not keys:
        return None
    if len(keys) != 1 or DRAFT_KEY_PATTERN.fullmatch(keys[0]) is None:
        raise RequestRejected(422, "INVALID_IDEMPOTENCY_KEY", "Provide one valid idempotency key.")
    return keys[0]


def install_conversation(
    router: APIRouter,
    engine: AsyncEngine,
    current_actor: Callable[..., object],
    model: ModelGateway,
    *,
    list_drafts: bool = False,
) -> None:
    service = ConversationService(engine, model)

    async def infer(
        actor: Actor, project_id: UUID, words: str, cid: UUID | None, request: Request
    ) -> IntentDraft:
        if not words.strip() or "\x00" in words:
            raise RequestRejected(422, "INVALID_REQUEST", "Invalid owner text.")
        key = draft_key(request)
        try:
            return await service.infer_draft(
                actor, project_id, words, cid, UUID(request.state.request_id), key
            )
        except DraftRequestConflict as error:
            raise RequestRejected(
                409, "IDEMPOTENCY_CONFLICT", "This key is already bound to a different request."
            ) from error
        except DraftRequestPending as error:
            raise RequestRejected(
                409, "DRAFT_REQUEST_PENDING", "The previous draft request has no confirmed result."
            ) from error
        except (ScopeDenied, ConversationNotFound) as error:
            raise missing() from error
        except GatewayError as error:
            raise RequestRejected(
                503,
                error.code,
                error.message or "Model request could not be completed.",
                # A key keeps a dispatched outcome and replays it; only busy releases the key.
                retryable=error.code == CAPACITY_BUSY or (key is None and error.retryable),
            ) from error

    @router.post(
        "/conversations",
        status_code=201,
        responses=BODY_ERRORS,
        openapi_extra=json_document(ConversationCommand),
    )
    async def new_conversation(
        request: Request, actor: Annotated[Actor, Depends(current_actor)]
    ) -> ConversationSummary:
        command = await body(request, ConversationCommand)
        try:
            async with engine.begin() as conn:
                await require_owner(conn, actor, command.project_id)
                conversation = await ConversationRepository(conn).create_conversation(
                    command.project_id, actor.id, uuid4()
                )
                await append_audit(
                    conn,
                    UUID(request.state.request_id),
                    "conversation_created",
                    "allowed",
                    actor_id=actor.id,
                    project_id=command.project_id,
                    target_id=conversation.id,
                )
                return conversation
        except ScopeDenied as error:
            raise missing() from error

    @router.post(
        "/conversations/{conversation_id}/messages",
        status_code=201,
        responses={**BODY_ERRORS, 409: {"model": ErrorBody}, 503: {"model": ErrorBody}},
        openapi_extra={**json_document(MessageCommand), "parameters": [DRAFT_KEY_PARAMETER]},
    )
    async def new_message(
        conversation_id: UUID,
        project_id: UUID,
        request: Request,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> IntentDraft:
        command = await body(request, MessageCommand)
        return await infer(actor, project_id, command.owner_words, conversation_id, request)

    @router.post(
        "/intent-drafts",
        status_code=201,
        responses={**BODY_ERRORS, 409: {"model": ErrorBody}, 503: {"model": ErrorBody}},
        openapi_extra={**json_document(DraftCommand), "parameters": [DRAFT_KEY_PARAMETER]},
    )
    async def new_draft(
        request: Request, actor: Annotated[Actor, Depends(current_actor)]
    ) -> IntentDraft:
        command = await body(request, DraftCommand)
        return await infer(actor, command.project_id, command.owner_words, None, request)

    if list_drafts:

        @router.get("/intent-drafts", responses={422: {"model": ErrorBody}})
        async def drafts(
            project_id: UUID,
            actor: Annotated[Actor, Depends(current_actor)],
            limit: Annotated[int, Query(ge=1, le=100)] = 50,
            cursor: UUID | None = None,
        ) -> DraftPage:
            try:
                async with engine.connect() as conn:
                    await require_owner(conn, actor, project_id)
                    items = await ConversationRepository(conn).list_drafts(
                        project_id, actor.id, limit + 1, cursor
                    )
            except ScopeDenied as error:
                raise missing() from error
            return DraftPage(
                items=items[:limit], next_cursor=items[limit - 1].id if len(items) > limit else None
            )

    @router.get("/intent-drafts/{draft_id}")
    async def get_draft(
        draft_id: UUID, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> IntentDraft:
        try:
            async with engine.connect() as conn:
                await require_owner(conn, actor, project_id)
                draft = await ConversationRepository(conn).get_draft(project_id, actor.id, draft_id)
                if draft is None:
                    raise missing()
                return draft
        except ScopeDenied as error:
            raise missing() from error

    @router.patch(
        "/intent-drafts/{draft_id}",
        responses={**BODY_ERRORS, 409: {"model": ErrorBody}},
        openapi_extra=json_document(DraftEdit),
    )
    async def edit_draft(
        draft_id: UUID,
        project_id: UUID,
        request: Request,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> IntentDraft:
        command = await body(request, DraftEdit)
        if command.confidence is not None:
            # The stored value would be the owner's, not the model's; refuse, don't drop it.
            raise RequestRejected(
                422,
                "DRAFT_CONFIDENCE_READ_ONLY",
                "Confidence is the model's hint; an owner edit clears it. Send null or omit it.",
            )
        try:
            async with engine.begin() as conn:
                await require_owner(conn, actor, project_id)
                repo = ConversationRepository(conn)
                current = await repo.get_draft(project_id, actor.id, draft_id)
                if current is None:
                    raise missing()
                if current.status == "COMMITTED":
                    raise RequestRejected(
                        409, "DRAFT_ALREADY_COMMITTED", "A committed draft cannot be edited."
                    )
                draft = await repo.edit_draft(
                    project_id,
                    actor.id,
                    draft_id,
                    command.expected_version,
                    confirm_candidate_scope(command, await fixture_targets(conn, project_id)),
                )
                if draft is None:
                    raise RequestRejected(409, "VERSION_CONFLICT", "Draft version has changed.")
                await append_audit(
                    conn,
                    UUID(request.state.request_id),
                    "intent_draft_edited",
                    "allowed",
                    actor_id=actor.id,
                    project_id=project_id,
                    target_id=draft.id,
                )
                return draft
        except ScopeDenied as error:
            raise missing() from error
