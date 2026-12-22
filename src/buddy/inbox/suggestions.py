from collections.abc import Awaitable, Callable
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from buddy.audit.repository import append_audit
from buddy.conversation.repository import ConversationRepository
from buddy.conversation.schemas import IntentProposal
from buddy.gateway.errors import ErrorBody
from buddy.gateway.limits import RequestRejected, bounded_json_body
from buddy.identity.repository import IdentityRepository, ScopeDenied
from buddy.model_gateway.routing import Caller
from buddy.model_gateway.service import CAPACITY_BUSY, GatewayError, ModelGateway
from common.actor import Actor, ProjectPermission
from common.strict_json import decode_json

type Intent = Literal["review_repository", "explain", "clarify"]

BODY_ERRORS: dict[int | str, dict[str, object]] = {
    code: {"model": ErrorBody} for code in (400, 408, 409, 413, 415, 422)
}


def request_document(model: type[BaseModel]) -> dict[str, object]:
    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": model.model_json_schema()}},
        }
    }


class SummaryProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    summary: Annotated[str, Field(min_length=1, max_length=1000)]
    intent: Intent
    target: None = None
    criteria: Annotated[list[Annotated[str, Field(max_length=256)]], Field(max_length=8)] = Field(
        default_factory=list
    )
    ambiguities: Annotated[list[Annotated[str, Field(max_length=256)]], Field(max_length=8)] = (
        Field(default_factory=list)
    )
    confidence: Annotated[float, Field(ge=0, le=1)] | None = None

    @field_validator("summary")
    @classmethod
    def safe_summary(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("NUL is unsupported")
        value.encode("utf-8")
        return value


class SuggestionView(BaseModel):
    id: UUID
    inbox_id: UUID
    source_ref: UUID
    source_version: int
    status: Literal["SUGGESTED", "ACCEPTED", "DISMISSED"]
    version: int
    intent: Intent
    summary: str
    trust: Literal["untrusted_data"] = "untrusted_data"


class SuggestionPage(BaseModel):
    items: list[SuggestionView]


class VersionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_version: Annotated[int, Field(ge=1, le=10000)]


class DecisionCommand(VersionCommand):
    decision: Literal["accept", "dismiss"]


class Accepted(BaseModel):
    draft_id: UUID


class Dismissed(BaseModel):
    status: Literal["DISMISSED"] = "DISMISSED"


def not_found() -> RequestRejected:
    return RequestRejected(404, "NOT_FOUND", "Resource not found.")


def conflict() -> RequestRejected:
    return RequestRejected(409, "SUGGESTION_CONFLICT", "Version or state prevents this decision.")


async def require(
    conn: AsyncConnection,
    actor: Actor,
    project_id: UUID,
    permission: ProjectPermission,
) -> None:
    try:
        await IdentityRepository(conn).require_project(actor, project_id, permission)
    except ScopeDenied as error:
        raise not_found() from error


async def parse[T: BaseModel](request: Request, model: type[T]) -> T:
    body = await bounded_json_body(request)
    try:
        return model.model_validate(decode_json(body))
    except (ValueError, ValidationError, RecursionError) as error:
        raise RequestRejected(422, "INVALID_REQUEST", "Invalid suggestion request.") from error


def model_failure(error: GatewayError) -> RequestRejected:
    if error.code == "MODEL_INPUT_LIMIT":
        # Ingress bounds characters; the model gateway bounds UTF-8 bytes. Retrying cannot help.
        return RequestRejected(422, error.code, "This message is too long to summarize.")
    return RequestRejected(
        503,
        error.code,
        "No valid summary was produced.",
        retryable=error.code == CAPACITY_BUSY,
    )


async def renewable(conn: AsyncConnection, args: dict[str, UUID]) -> bool:
    """The live suggestion expired before the owner decided it."""
    found = await conn.scalar(
        text("""
        SELECT 1 FROM inbox.inbox_suggestions
        WHERE inbox_id=:inbox_id AND project_id=:project_id AND status='SUGGESTED'
          AND expires_at <= now()
        """),
        args,
    )
    return found is not None


def idempotency_key(request: Request) -> str:
    values = request.headers.getlist("idempotency-key")
    if (
        len(values) != 1
        or not 1 <= len(values[0]) <= 128
        or any(not 33 <= ord(char) <= 126 for char in values[0])
    ):
        raise RequestRejected(422, "INVALID_REQUEST", "A valid Idempotency-Key is required.")
    return sha256(values[0].encode()).hexdigest()


def install_suggestions(
    router: APIRouter,
    engine: AsyncEngine,
    current_actor: Callable[..., Awaitable[Actor]],
    model: ModelGateway,
) -> None:
    @router.get("/inbox/{inbox_id}/suggestions", responses={422: {"model": ErrorBody}})
    async def suggestions(
        inbox_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> SuggestionPage:
        async with engine.begin() as conn:
            await require(conn, actor, project_id, ProjectPermission.READ)
            args = {"inbox_id": inbox_id, "project_id": project_id}
            exists = await conn.scalar(
                text("""
                SELECT 1 FROM inbox.inbound_events
                WHERE id=:inbox_id AND project_id=:project_id AND retain_until > now()
                """),
                args,
            )
            if not exists:
                raise not_found()
            rows = await conn.execute(
                text("""
                SELECT id, inbox_id, source_ref, source_version, status, version, intent,
                       payload->>'summary' AS summary
                FROM inbox.inbox_suggestions
                WHERE inbox_id=:inbox_id AND project_id=:project_id AND expires_at > now()
                """),
                args,
            )
            return SuggestionPage(
                items=[SuggestionView.model_validate(dict(r)) for r in rows.mappings()]
            )

    @router.post(
        "/inbox/{inbox_id}/suggestions",
        status_code=201,
        responses=BODY_ERRORS,
        openapi_extra=request_document(VersionCommand),
    )
    async def summarize(
        request: Request,
        inbox_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> SuggestionView:
        command = await parse(request, VersionCommand)
        args = {"inbox_id": inbox_id, "project_id": project_id}
        async with engine.begin() as conn:
            await require(conn, actor, project_id, ProjectPermission.REVIEW)
            state = (
                await conn.execute(
                    text("""
                    SELECT status, version FROM inbox.inbound_events
                    WHERE id=:inbox_id AND project_id=:project_id AND retain_until > now()
                    """),
                    args,
                )
            ).one_or_none()
            if state is None:
                raise not_found()
            if state.version != command.expected_version:
                raise conflict()
            renewing = state.status == "SUMMARIZED" and await renewable(conn, args)
            if state.status != "NEW" and not renewing:
                raise conflict()
            source = await conn.scalar(
                text("SELECT inbox.read_inbound_body(:actor_id,:project_id,:inbox_id)"),
                {**args, "actor_id": actor.id},
            )
            if not isinstance(source, str):
                raise not_found()
        try:
            proposal = await model.generate(
                purpose="inbox_summary",
                caller=Caller("inbox", "inbox", "1"),
                project_id=project_id,
                scope_id=inbox_id,
                policy="private",
                untrusted_text=source,
                validate=SummaryProposal.model_validate,
            )
        except GatewayError as error:
            raise model_failure(error) from error

        async with engine.begin() as conn:
            await require(conn, actor, project_id, ProjectPermission.REVIEW)
            parent = (
                await conn.execute(
                    text("""
                    UPDATE inbox.inbound_events SET status='SUMMARIZED', version=version+1
                    WHERE id=:inbox_id AND project_id=:project_id AND retain_until > now()
                      AND status=:expected_status AND version=:expected_version
                    RETURNING source_ref, source_digest, retain_until
                    """),
                    {
                        **args,
                        "expected_status": "SUMMARIZED" if renewing else "NEW",
                        "expected_version": command.expected_version,
                    },
                )
            ).one_or_none()
            if parent is None:
                raise conflict()
            if renewing:
                # The locked parent serializes this with decisions. The expired row stays as
                # undecided history and can never be accepted or dismissed.
                superseded = await conn.scalar(
                    text("""
                    UPDATE inbox.inbox_suggestions SET status='EXPIRED', version=version+1
                    WHERE inbox_id=:inbox_id AND project_id=:project_id AND status='SUGGESTED'
                      AND expires_at <= now()
                    RETURNING id
                    """),
                    args,
                )
                if superseded is None:
                    raise conflict()
            suggestion_id = uuid4()
            await conn.execute(
                text("""
                INSERT INTO inbox.inbox_suggestions (
                    id, inbox_id, project_id, source_version, source_ref, source_digest,
                    status, version, intent, payload, expires_at
                )
                VALUES (
                    :id, :inbox_id, :project_id, :source_version, :source_ref, :source_digest,
                    'SUGGESTED', 1, :intent, CAST(:payload AS jsonb),
                    least(:retain_until, now() + interval '7 days')
                )
                """),
                {
                    **args,
                    "id": suggestion_id,
                    "source_version": command.expected_version,
                    "source_ref": parent.source_ref,
                    "source_digest": parent.source_digest,
                    "intent": proposal.intent,
                    "payload": proposal.model_dump_json(include={"summary"}),
                    "retain_until": parent.retain_until,
                },
            )
            await append_audit(
                conn,
                UUID(request.state.request_id),
                "suggestion_created",
                "allowed",
                actor_id=actor.id,
                project_id=project_id,
                target_id=suggestion_id,
            )
            return SuggestionView(
                id=suggestion_id,
                inbox_id=inbox_id,
                source_ref=parent.source_ref,
                source_version=command.expected_version,
                status="SUGGESTED",
                version=1,
                intent=proposal.intent,
                summary=proposal.summary,
            )

    @router.post(
        "/suggestions/{suggestion_id}/decision",
        responses=BODY_ERRORS,
        openapi_extra={
            **request_document(DecisionCommand),
            "parameters": [
                {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "string", "minLength": 1, "maxLength": 128},
                }
            ],
        },
    )
    async def decide(
        request: Request,
        suggestion_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> Accepted | Dismissed:
        command = await parse(request, DecisionCommand)
        request_key = idempotency_key(request)
        args = {"id": suggestion_id, "project_id": project_id}
        async with engine.begin() as conn:
            await require(conn, actor, project_id, ProjectPermission.REVIEW)
            parent = (
                await conn.execute(
                    text("""
                    SELECT e.status FROM inbox.inbound_events e
                    JOIN inbox.inbox_suggestions s ON s.inbox_id=e.id AND s.project_id=e.project_id
                    WHERE s.id=:id AND e.project_id=:project_id AND e.retain_until > now()
                    FOR UPDATE OF e
                    """),
                    args,
                )
            ).one_or_none()
            if parent is None:
                raise not_found()
            saved = (
                await conn.execute(
                    text("""
                    SELECT status, version, intent, source_ref, decision_key, decision_version,
                           decided_by, draft_id, expires_at > statement_timestamp() AS active
                    FROM inbox.inbox_suggestions WHERE id=:id AND project_id=:project_id
                    FOR UPDATE
                    """),
                    args,
                )
            ).one()
            if saved.status != "SUGGESTED":
                if (
                    saved.decision_key != request_key
                    or saved.decided_by != actor.id
                    or saved.decision_version != command.expected_version
                    or (command.decision == "accept") != (saved.status == "ACCEPTED")
                ):
                    raise conflict()
                return Accepted(draft_id=saved.draft_id) if saved.draft_id else Dismissed()
            if (
                not saved.active
                or parent.status != "SUMMARIZED"
                or saved.version != command.expected_version
            ):
                raise conflict()
            draft_id = None
            if command.decision == "accept":
                # Only an inert intent label survives provider output. Targets/criteria must
                # come from an authenticated owner edit; model text never confers authority.
                proposed = (
                    IntentProposal(intent="explain")
                    if saved.intent == "explain"
                    else IntentProposal(
                        intent="clarify",
                        ambiguities=["Confirm the intended scope and target."],
                    )
                )
                draft = await ConversationRepository(conn).create_draft(
                    actor_id=actor.id,
                    project_id=project_id,
                    proposed=proposed,
                    owner_message_id=None,
                    source_suggestion_id=suggestion_id,
                    source_ref=saved.source_ref,
                    draft_id=uuid4(),
                )
                draft_id = draft.id
            await conn.execute(
                text("""
                UPDATE inbox.inbox_suggestions
                SET status=:status, version=version+1, decided_by=:actor_id,
                    decided_at=now(), decision_key=:decision_key,
                    decision_version=:decision_version, draft_id=:draft_id
                WHERE id=:id AND project_id=:project_id
                """),
                {
                    **args,
                    "status": "ACCEPTED" if draft_id else "DISMISSED",
                    "actor_id": actor.id,
                    "decision_key": request_key,
                    "decision_version": command.expected_version,
                    "draft_id": draft_id,
                },
            )
            await append_audit(
                conn,
                UUID(request.state.request_id),
                "suggestion_accepted" if draft_id else "suggestion_dismissed",
                "allowed",
                actor_id=actor.id,
                project_id=project_id,
                target_id=suggestion_id,
            )
            return Accepted(draft_id=draft_id) if draft_id else Dismissed()
