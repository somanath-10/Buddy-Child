from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.identity.tokens import VerifiedIdentity
from common.actor import Actor, ProjectPermission, ProjectScope


class ScopeDenied(Exception):
    pass


class ProjectSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    name: str


class IdentityRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def resolve(self, verified: VerifiedIdentity) -> Actor | None:
        actor_id = (
            await self._connection.execute(
                text("""
            SELECT id FROM identity.identities
            WHERE issuer = :issuer AND subject = :subject AND active
            """),
                {"issuer": verified.issuer, "subject": verified.subject},
            )
        ).scalar_one_or_none()
        if actor_id is None:
            return None
        return Actor(UUID(str(actor_id)))

    async def projects(self, actor: Actor, after: UUID | None, limit: int) -> list[ProjectSummary]:
        rows = await self._connection.execute(
            text("""
            SELECT p.id, p.name FROM identity.projects p JOIN identity.memberships m ON m.project_id = p.id
            JOIN identity.identities a ON a.id = m.actor_id AND a.active
            WHERE m.actor_id = :actor_id AND m.active AND p.active
              AND (CAST(:after AS uuid) IS NULL OR p.id > :after)
            ORDER BY p.id LIMIT :page_size
            """),
            {"actor_id": actor.id, "after": after, "page_size": limit},
        )
        return [ProjectSummary.model_validate(dict(row)) for row in rows.mappings()]

    async def require_project(
        self,
        actor: Actor,
        project_id: UUID,
        permission: ProjectPermission,
    ) -> ProjectScope:
        role = (
            await self._connection.execute(
                text("""
            SELECT m.role FROM identity.memberships m JOIN identity.projects p ON p.id = m.project_id
            JOIN identity.identities a ON a.id = m.actor_id AND a.active
            WHERE m.actor_id = :actor_id AND m.project_id = :project_id AND m.active AND p.active
            """),
                {"actor_id": actor.id, "project_id": project_id},
            )
        ).scalar_one_or_none()
        allowed = ("owner", "viewer") if permission == ProjectPermission.READ else ("owner",)
        if role not in allowed:
            raise ScopeDenied
        return ProjectScope(project_id, actor)

    async def mapped_project(self, scope_key: str) -> UUID | None:
        project_id = (
            await self._connection.execute(
                text("""
            SELECT id FROM identity.projects WHERE scope_key = :scope_key AND active
            """),
                {"scope_key": scope_key},
            )
        ).scalar_one_or_none()
        return UUID(str(project_id)) if project_id is not None else None
