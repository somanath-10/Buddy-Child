"""Scoped bounded cleanup. Immutable evidence/holds pin the ready state via FKs."""

import asyncio
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.artifact_service.contracts import ArtifactDenied, ArtifactUnavailable
from buddy.artifact_service.repository import audit, authorize, binding
from common.actor import ProjectScope
from integrations.object_store import BlobError, BlobStore

# The report and the janitor use the same eligibility predicate and ordering.
# Interrupted deletions sort after new candidates, and in random order among themselves,
# so an object the provider keeps refusing to delete cannot starve the others.
# Only the janitor reads storage references and claims rows.
_CANDIDATE_PAGE = """
FROM artifacts.artifacts a
WHERE a.actor_id=:actor AND a.project_id=:project AND a.backend_mode=:mode
  AND (a.state='deleting'
    OR (a.state='staged' AND a.updated_at<=statement_timestamp()-interval '15 minutes')
    OR (a.state='ready' AND a.retain_until<=statement_timestamp()))
  AND NOT EXISTS (SELECT FROM artifacts.holds h WHERE h.artifact_id=a.id)
  AND NOT EXISTS (SELECT FROM artifacts.links l WHERE l.artifact_id=a.id)
ORDER BY a.state='deleting',CASE WHEN a.state='deleting' THEN random() END,a.updated_at,a.id
LIMIT :limit
"""


class CleanupIncomplete(ArtifactUnavailable):
    """Every claimed row was attempted, but some provider deletions failed. Counts only."""

    def __init__(self, removed: int, failed: int) -> None:
        super().__init__()
        self.removed, self.failed = removed, failed


@dataclass(frozen=True, slots=True)
class CleanupPreview:
    stale_staged: int
    expired_ready: int
    deleting: int
    has_more: bool


async def preview(
    engine: AsyncEngine, scope: ProjectScope, *, mode: str, limit: int = 50
) -> CleanupPreview:
    """Read a bounded candidate page, never object references, bytes or a deletion claim."""
    if (
        mode not in ("fixture_simulated", "managed_key")
        or type(limit) is not int
        or not 1 <= limit <= 100
    ):
        raise ArtifactDenied()
    async with engine.begin() as conn:
        await conn.execute(text("SET TRANSACTION READ ONLY"))
        await authorize(conn, scope)
        states = (
            await conn.scalars(
                text("SELECT a.state " + _CANDIDATE_PAGE),
                {**binding(scope), "mode": mode, "limit": limit + 1},
            )
        ).all()
        await authorize(conn, scope)
    page = states[:limit]
    return CleanupPreview(
        page.count("staged"), page.count("ready"), page.count("deleting"), len(states) > limit
    )


async def collect(engine: AsyncEngine, store: BlobStore, scope: ProjectScope, limit: int) -> int:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ArtifactDenied()
    # A deleting row is invisible and no longer linkable. A crash before
    # tombstoning is retryable because the same immutable key is never reused.
    async with engine.begin() as conn:
        await authorize(conn, scope)
        rows = (
            await conn.execute(
                text(
                    "SELECT a.id,a.object_ref,a.state "
                    + _CANDIDATE_PAGE
                    + " FOR UPDATE OF a SKIP LOCKED"
                ),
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
    removed = failed = 0
    for row in rows:
        try:
            await asyncio.to_thread(store.delete, row.object_ref)
        except (BlobError, OSError):
            # The row stays 'deleting' and is retried by a later sweep.
            failed += 1
            continue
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
    if failed:
        raise CleanupIncomplete(removed, failed)
    return removed
