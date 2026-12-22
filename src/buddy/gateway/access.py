from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Security
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.audit.repository import append_audit
from buddy.conversation.routes import install_conversation
from buddy.gateway.errors import ErrorBody, error_response
from buddy.gateway.failures import is_transient, log_failure
from buddy.gateway.limits import RateLimit, RequestRejected, bounded_json_body, source_key
from buddy.gateway.settings import Settings
from buddy.goals.routes import install_goals
from buddy.identity.repository import IdentityRepository, ProjectSummary, ScopeDenied
from buddy.identity.tokens import AuthenticationDenied, TokenVerifier
from buddy.inbox.admission import AdmissionService
from buddy.inbox.contracts import InboundReceipt, InboxPage, ReviewCommand, ReviewReceipt
from buddy.inbox.legacy import InboxPage as LegacyInboxPage
from buddy.inbox.repository import InboxDenied, InboxRepository
from buddy.inbox.suggestions import install_suggestions
from buddy.model_gateway.service import ModelGateway
from common.actor import Actor, ProjectPermission
from common.strict_json import decode_json
from integrations.ingress.signing import IngressRejected
from integrations.ingress.webhook import PROVIDER, WebhookIngress, WebhookMessage

if TYPE_CHECKING:
    from integrations.object_store import BlobStore

type FixtureSurface = Literal[
    "p01", "p02", "p03", "p04", "p05", "p06", "p07", "p09", "p11", "current"
]

BODY_ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    code: {"model": ErrorBody} for code in (400, 408, 409, 413, 415, 422)
}


class WhoAmI(BaseModel):
    actor_id: UUID


class ProjectPage(BaseModel):
    items: list[ProjectSummary]
    next_cursor: UUID | None


def trace_id(request: Request) -> UUID:
    return UUID(request.state.request_id)


def install_access(
    app: FastAPI,
    engine: AsyncEngine,
    settings: Settings,
    verifier: TokenVerifier,
    ingress_key: str,
    *,
    fixture_surface: FixtureSurface,
    artifact_store: "BlobStore | None" = None,
    allow_isolated_goals: bool = False,
    audit_engine: AsyncEngine | None = None,
) -> None:
    audit_engine = engine if audit_engine is None else audit_engine
    router = APIRouter(
        prefix="/api/v1",
        responses={
            401: {"model": ErrorBody},
            403: {"model": ErrorBody},
            404: {"model": ErrorBody},
            429: {"model": ErrorBody},
            503: {"model": ErrorBody},
        },
    )
    source_limit, actor_limit = (
        RateLimit(settings.request_limit_per_minute),
        RateLimit(settings.actor_limit_per_minute),
    )
    proxies = settings.proxy_networks
    bearer = HTTPBearer(auto_error=False)
    webhook = WebhookIngress(ingress_key)
    admission = AdmissionService(engine)
    webhook_schema = WebhookMessage.model_json_schema()
    webhook_schema["properties"]["attachments"]["items"] = webhook_schema.pop("$defs")[
        "AttachmentMetadata"
    ]

    @app.exception_handler(RequestRejected)
    async def reject_request(request: Request, error: RequestRejected) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else None
        if error.status == 429:
            headers = {"Retry-After": "60"}
        return error_response(
            request,
            error.status,
            error.code,
            error.message,
            retryable=error.retryable,
            headers=headers,
        )

    @app.exception_handler(SQLAlchemyError)
    async def unavailable(request: Request, error: SQLAlchemyError) -> JSONResponse:
        log_failure("database_error", request, error)
        if not is_transient(error):
            return error_response(
                request, 500, "INTERNAL_ERROR", "The request could not be completed."
            )
        return error_response(
            request,
            503,
            "DEPENDENCY_UNAVAILABLE",
            "A required dependency is unavailable.",
            retryable=True,
        )

    async def request_limits(request: Request) -> None:
        # Uvicorn ignores forwarding headers. Only a configured proxy peer may name its client.
        if not source_limit.allow(source_key(request, proxies)):
            raise RequestRejected(429, "RATE_LIMITED", "Request rate exceeded.")
        origins = request.headers.getlist("origin")
        if origins and origins != [settings.allowed_origin]:
            raise RequestRejected(403, "ORIGIN_DENIED", "Origin is outside the allowed scope.")

    async def current_actor(
        request: Request,
        signing: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)],
    ) -> Actor:
        await request_limits(request)
        verified = None
        if signing is not None and len(request.headers.getlist("authorization")) == 1:
            if len(signing.credentials) <= 4096:
                try:
                    verified = verifier.verify(signing.credentials)
                except AuthenticationDenied:
                    verified = None
        if verified is not None and not actor_limit.allow(verified.subject):
            raise RequestRejected(429, "RATE_LIMITED", "Actor rate exceeded.")
        actor = None
        if verified is not None:
            # A read-only lookup; it commits nothing.
            async with engine.connect() as connection:
                actor = await IdentityRepository(connection).resolve(verified)
        if actor is None:
            # Denials are written through their own small pool, so a flood of
            # unauthenticated requests cannot hold the owners' connections.
            async with audit_engine.begin() as connection:
                await append_audit(connection, trace_id(request), "identity_denied", "denied")
            status = 403 if verified is not None else 401
            raise RequestRejected(
                status, "IDENTITY_DENIED", "A verified owner identity is required."
            )
        return actor

    @router.get("/me")
    async def me(actor: Annotated[Actor, Depends(current_actor)]) -> WhoAmI:
        return WhoAmI(actor_id=actor.id)

    @router.get("/projects", responses={422: {"model": ErrorBody}})
    async def projects(
        actor: Annotated[Actor, Depends(current_actor)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: UUID | None = None,
    ) -> ProjectPage:
        async with engine.connect() as connection:
            rows = await IdentityRepository(connection).projects(actor, cursor, limit + 1)
        return ProjectPage(
            items=rows[:limit], next_cursor=rows[limit - 1].id if len(rows) > limit else None
        )

    @router.get(
        "/inbox",
        responses={422: {"model": ErrorBody}},
        response_model=InboxPage
        if fixture_surface in ("p07", "p09", "p11", "current")
        else LegacyInboxPage,
    )
    async def inbox(
        request: Request,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: UUID | None = None,
    ) -> InboxPage:
        async with engine.begin() as connection:
            try:
                scope = await IdentityRepository(connection).require_project(
                    actor, project_id, ProjectPermission.READ
                )
            except ScopeDenied:
                await append_audit(
                    connection, trace_id(request), "identity_denied", "denied", actor_id=actor.id
                )
            else:
                rows = await InboxRepository(connection).page(
                    scope,
                    cursor,
                    limit + 1,
                    include_issues=fixture_surface in ("p07", "p09", "p11", "current"),
                )
                return InboxPage(
                    items=rows[:limit],
                    next_cursor=rows[limit - 1].id if len(rows) > limit else None,
                )
        raise RequestRejected(404, "NOT_FOUND", "Resource not found.")

    @router.post(
        "/inbox/{inbox_id}/review",
        responses=BODY_ERROR_RESPONSES,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": ReviewCommand.model_json_schema()},
                },
            }
        },
    )
    async def review(
        request: Request,
        inbox_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> ReviewReceipt:
        body = await bounded_json_body(request)
        try:
            command = ReviewCommand.model_validate(decode_json(body))
        except (ValueError, ValidationError, RecursionError) as error:
            raise RequestRejected(422, "INVALID_REQUEST", "Invalid review request.") from error
        async with engine.begin() as connection:
            try:
                scope = await IdentityRepository(connection).require_project(
                    actor, project_id, ProjectPermission.REVIEW
                )
                receipt, changed = await InboxRepository(connection).review(
                    scope, inbox_id, command
                )
            except ScopeDenied:
                await append_audit(
                    connection, trace_id(request), "review_denied", "denied", actor_id=actor.id
                )
                denial = RequestRejected(404, "NOT_FOUND", "Resource not found.")
            except InboxDenied as error:
                await append_audit(
                    connection,
                    trace_id(request),
                    "review_denied",
                    "denied",
                    actor_id=actor.id,
                    project_id=project_id,
                    target_id=inbox_id if error.status != 404 else None,
                )
                message = {
                    "NOT_FOUND": "Resource not found.",
                    "CAPABILITY_DISABLED": "Accept is available in a later phase.",
                    "REVIEW_CONFLICT": "The current inbox version or status prevents this review.",
                }[error.code]
                denial = RequestRejected(error.status, error.code, message)
            else:
                if changed:
                    await append_audit(
                        connection,
                        trace_id(request),
                        "inbox_dismissed" if receipt.decision == "dismiss" else "inbox_reviewed",
                        "allowed",
                        actor_id=actor.id,
                        project_id=project_id,
                        target_id=inbox_id,
                    )
                return receipt
        raise denial

    @router.post(
        "/webhooks/{provider}",
        status_code=202,
        responses=BODY_ERROR_RESPONSES,
        description="Signed fixture webhook. Verified deliveries create only untrusted inbox data.",
        openapi_extra={
            "parameters": [
                {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
                for name in ("X-Buddy-Source", "X-Buddy-Timestamp", "X-Buddy-Signature")
            ],
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": webhook_schema}},
            },
        },
    )
    async def hook(request: Request, provider: str) -> InboundReceipt:
        await request_limits(request)
        if provider != PROVIDER:
            raise RequestRejected(404, "UNSUPPORTED_CHANNEL", "Ingress provider is unavailable.")
        raw = await bounded_json_body(request)

        def header(key: str) -> str:
            values = request.headers.getlist(key)
            return values[0] if len(values) == 1 else ""

        try:
            return await admission.receive(
                webhook,
                trace_id(request),
                source=header("x-buddy-source"),
                timestamp=header("x-buddy-timestamp"),
                signature=header("x-buddy-signature"),
                raw=raw,
            )
        except IngressRejected as error:
            raise RequestRejected(error.status, error.code, "Delivery rejected.") from error

    if fixture_surface != "p01":
        model = ModelGateway(engine)
        install_conversation(
            router, engine, current_actor, model, list_drafts=fixture_surface == "current"
        )
        install_suggestions(router, engine, current_actor, model)
        if fixture_surface not in ("p01", "p02"):
            install_goals(
                router,
                engine,
                current_actor,
                model,
                start_workflow=fixture_surface
                in ("p04", "p05", "p06", "p07", "p09", "p11", "current"),
                allow_isolated_goals=allow_isolated_goals if fixture_surface == "current" else None,
            )
        if fixture_surface in ("p04", "p05", "p06", "p07", "p09", "p11", "current"):
            from buddy.gateway.workflow_routes import install_workflow_routes
            from buddy.owner_decisions.routes import install_questions

            install_workflow_routes(router, engine, current_actor)
            install_questions(router, engine, current_actor)

    if fixture_surface in ("p05", "p06", "p07", "p09", "p11", "current"):
        from buddy.policy.routes import install_actions

        install_actions(router, engine, current_actor)

    if fixture_surface in ("p07", "p09", "p11", "current"):
        from buddy.artifact_service.routes import install_artifacts
        from buddy.gateway.source_read import install_source_read
        from buddy.memory.routes import install_memory

        install_memory(router, engine, current_actor)
        install_artifacts(router, engine, current_actor, artifact_store)
        install_source_read(router, engine, current_actor)

    if fixture_surface in ("p09", "p11", "current"):
        from buddy.verification.routes import install_verification

        install_verification(router, engine, current_actor)

    if fixture_surface in ("p11", "current"):
        from buddy.shadow_observer.routes import install_learning_summary

        install_learning_summary(
            router, engine, current_actor, canonical_alias=fixture_surface == "current"
        )

    if fixture_surface == "current":
        from buddy.gateway.console_routes import install_console_routes

        install_console_routes(router, engine, current_actor)

    app.include_router(router)
