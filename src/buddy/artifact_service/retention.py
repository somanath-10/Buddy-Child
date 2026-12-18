"""Scoped bounded cleanup. Immutable evidence/holds pin the ready state via FKs."""

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.artifact_service.contracts import ArtifactDenied, ArtifactUnavailable
from buddy.artifact_service.repository import audit, authorize, binding
from common.actor import ProjectScope
from integrations.object_store import BlobError, BlobStore


async def collect(engine: AsyncEngine, store: BlobStore, scope: ProjectScope, limit: int) -> int:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ArtifactDenied()
    # A deleting row is invisible and no longer linkable. A crash before
    # tombstoning is retryable because the same immutable key is never reused.
    async with engine.begin() as conn:
        await authorize(conn, scope)
        rows = (
            await conn.execute(
                text("""
            SELECT a.id,a.object_ref,a.state
            FROM artifacts.artifacts a
            WHERE a.actor_id=:actor AND a.project_id=:project AND a.backend_mode=:mode
              AND (a.state='deleting'
                OR (a.state='staged' AND a.updated_at<=statement_timestamp()-interval '15 minutes')
                OR (a.state='ready' AND a.retain_until<=statement_timestamp()))
              AND NOT EXISTS (SELECT FROM artifacts.holds h WHERE h.artifact_id=a.id)
              AND NOT EXISTS (SELECT FROM artifacts.links l WHERE l.artifact_id=a.id)
            ORDER BY a.updated_at,a.id LIMIT :limit FOR UPDATE OF a SKIP LOCKED
        """),
                {**binding(scope), "mode": store.mode, "limit": limit},
            )
        ).all()
        for row in rows:
            if row.state != "deleting":
                await conn.execute(
                    text("""
                    UPDATE artifacts.artifacts SET state='deleting'
                    WHERE id=:id AND project_id=:project AND actor_id=:actor
                """),
                    binding(scope, row.id),
                )
                await audit(conn, scope, row.id, "artifact_deleting")
    removed = 0
    for row in rows:
        try:
            await asyncio.to_thread(store.delete, row.object_ref)
        except (BlobError, OSError):
            raise ArtifactUnavailable() from None
        async with engine.begin() as conn:
            await authorize(conn, scope)
            done = await conn.scalar(
                text("""
                UPDATE artifacts.artifacts SET state='deleted',deleted_at=statement_timestamp()
                WHERE id=:id AND actor_id=:actor AND project_id=:project AND state='deleting'
                RETURNING id
            """),
                binding(scope, row.id),
            )
            if done is not None:
                await audit(conn, scope, row.id, "artifact_deleted")
                removed += 1
    return removed
