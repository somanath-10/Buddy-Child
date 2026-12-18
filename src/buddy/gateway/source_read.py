"""Owner-only, read-only synthetic repository API. Reads never admit an inbox item."""

from collections.abc import Awaitable, Callable
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.audit.repository import append_audit
from buddy.gateway.errors import ErrorBody
from buddy.gateway.limits import RequestRejected
from buddy.identity.repository import IdentityRepository, ScopeDenied
from common.actor import Actor, ProjectPermission
from integrations.github.read_adapter import (
    COMMIT_SHA,
    MAX_BYTES,
    PAGE_LIMIT,
    Filter,
    GitReadAdapter,
    Issue,
    IssuePage,
    PullRequest,
    SourceDenied,
    Tree,
)


class RepositoryQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    repo_id: str | None = Field(default=None, min_length=1, max_length=64)


class IssuesQuery(RepositoryQuery):
    cursor: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    state: Filter = "all"
    limit: int = Field(default=PAGE_LIMIT, ge=1, le=PAGE_LIMIT)


class TreeQuery(RepositoryQuery):
    commit_sha: str = Field(default=COMMIT_SHA, pattern="^[a-f0-9]{64}$")
    page: int = Field(default=1, ge=1, le=PAGE_LIMIT)
    limit: int = Field(default=PAGE_LIMIT, ge=1, le=PAGE_LIMIT)


class BlobQuery(RepositoryQuery):
    commit_sha: str = Field(pattern="^[a-f0-9]{64}$")
    path: str = Field(min_length=1, max_length=128)
    max_bytes: int = Field(default=MAX_BYTES, ge=1, le=MAX_BYTES)


class SourceBlob(BaseModel):
    repo_id: str
    commit_sha: str
    path: str
    sha256: str
    text: str = Field(repr=False)
    trust: Literal["untrusted_data"] = "untrusted_data"


def install_source_read(
    router: APIRouter,
    engine: AsyncEngine,
    current_actor: Callable[..., Awaitable[Actor]],
) -> None:
    api = APIRouter(prefix="/projects/{project_id}", responses={422: {"model": ErrorBody}})

    async def read[T](
        request: Request,
        actor: Actor,
        project_id: UUID,
        query: RepositoryQuery,
        operation: Callable[[GitReadAdapter], T],
    ) -> T:
        if len(request.query_params.multi_items()) != len(request.query_params):
            raise RequestRejected(422, "INVALID_REQUEST", "Duplicate query fields.")
        try:
            async with engine.connect() as conn:
                await IdentityRepository(conn).require_project(
                    actor, project_id, ProjectPermission.REVIEW
                )
                broker = await GitReadAdapter.for_project(conn, project_id)
                if query.repo_id is not None:
                    broker.resolve_repository(project_id, broker.installation_id, query.repo_id)
                return operation(broker)
        except (ScopeDenied, SourceDenied):
            raise RequestRejected(404, "NOT_FOUND", "Resource not found.") from None

    @api.get("/issues")
    async def issues(
        request: Request,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
        query: Annotated[IssuesQuery, Query()],
    ) -> IssuePage:
        return await read(
            request,
            actor,
            project_id,
            query,
            lambda b: b.list_issues(b.repo_id, query.cursor, query.state, query.limit),
        )

    @api.get("/issues/{number}")
    async def issue(
        request: Request,
        project_id: UUID,
        number: int,
        actor: Annotated[Actor, Depends(current_actor)],
        query: Annotated[RepositoryQuery, Query()],
    ) -> Issue:
        return await read(
            request, actor, project_id, query, lambda b: b.get_issue(b.repo_id, number)
        )

    @api.get("/pulls/{number}")
    async def pull_request(
        request: Request,
        project_id: UUID,
        number: int,
        actor: Annotated[Actor, Depends(current_actor)],
        query: Annotated[RepositoryQuery, Query()],
    ) -> PullRequest:
        return await read(
            request, actor, project_id, query, lambda b: b.get_pull_request(b.repo_id, number)
        )

    @api.get("/source/tree")
    async def tree(
        request: Request,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
        query: Annotated[TreeQuery, Query()],
    ) -> Tree:
        return await read(
            request,
            actor,
            project_id,
            query,
            lambda b: b.list_tree(query.commit_sha, query.page, query.limit),
        )

    @api.get("/source/blob")
    async def blob(
        request: Request,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
        query: Annotated[BlobQuery, Query()],
    ) -> SourceBlob:
        def fetch(broker: GitReadAdapter) -> SourceBlob:
            data = broker.read_blob(query.commit_sha, query.path, query.max_bytes)
            return SourceBlob(
                repo_id=broker.repo_id,
                commit_sha=query.commit_sha,
                path=query.path,
                sha256=sha256(data).hexdigest(),
                text=data.decode("ascii"),
            )

        return await read(request, actor, project_id, query, fetch)

    async def deny_write(
        request: Request, project_id: UUID, actor: Annotated[Actor, Depends(current_actor)]
    ) -> None:
        async with engine.begin() as conn:
            try:
                await IdentityRepository(conn).require_project(
                    actor, project_id, ProjectPermission.REVIEW
                )
            except ScopeDenied:
                scope = None
            else:
                scope = project_id
            await append_audit(
                conn,
                UUID(request.state.request_id),
                "source_write_denied",
                "denied",
                actor_id=actor.id,
                project_id=scope,
            )
        if scope is None:
            raise RequestRejected(404, "NOT_FOUND", "Resource not found.")
        raise RequestRejected(403, "SOURCE_READ_ONLY", "Repository writes are disabled.")

    for section in ("issues", "pulls", "source"):
        for suffix in ("", "/{rest:path}"):
            api.add_api_route(
                f"/{section}{suffix}",
                deny_write,
                methods=["POST", "PUT", "PATCH", "DELETE"],
                include_in_schema=False,
            )
    router.include_router(api)
