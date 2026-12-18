"""Owner-only UUID reads. No bucket names, object handles, uploads or signed URLs."""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.artifact_service import (
    ArtifactDenied,
    ArtifactService,
    ArtifactUnavailable,
    ArtifactView,
)
from buddy.gateway.errors import ErrorBody
from buddy.gateway.limits import RequestRejected
from common.actor import Actor, ProjectScope
from integrations.object_store import BlobStore


def install_artifacts(
    router: APIRouter,
    engine: AsyncEngine,
    current_actor: Callable[..., object],
    blob_store: BlobStore | None,
) -> None:
    service = ArtifactService(engine, blob_store)
    errors: dict[int | str, dict[str, object]] = {422: {"model": ErrorBody}}

    @router.get("/goals/{goal_id}/artifacts", responses=errors)
    async def refs(
        request: Request,
        goal_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> list[UUID]:
        try:
            return await service.goal_refs(
                ProjectScope(project_id, actor), goal_id, trace=UUID(request.state.request_id)
            )
        except ArtifactDenied:
            raise RequestRejected(404, "NOT_FOUND", "Resource not found.") from None

    @router.get("/artifacts/{artifact_id}", responses=errors)
    async def metadata(
        request: Request,
        artifact_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> ArtifactView:
        try:
            return await service.metadata(
                ProjectScope(project_id, actor), artifact_id, trace=UUID(request.state.request_id)
            )
        except ArtifactDenied:
            raise RequestRejected(404, "NOT_FOUND", "Resource not found.") from None

    @router.get(
        "/artifacts/{artifact_id}/download",
        response_class=Response,
        responses={
            **errors,
            200: {
                "content": {
                    "application/octet-stream": {
                        "schema": {
                            "type": "string",
                            "format": "binary",
                        }
                    }
                }
            },
        },
    )
    async def download(
        request: Request,
        artifact_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> Response:
        try:
            body = await service.download(
                ProjectScope(project_id, actor), artifact_id, trace=UUID(request.state.request_id)
            )
        except ArtifactUnavailable:
            raise RequestRejected(503, "ARTIFACT_UNAVAILABLE", "Artifact unavailable.") from None
        except ArtifactDenied:
            raise RequestRejected(404, "NOT_FOUND", "Resource not found.") from None
        return Response(
            body,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{artifact_id}.bin"',
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "X-Content-Type-Options": "nosniff",
            },
        )
