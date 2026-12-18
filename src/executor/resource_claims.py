"""Physical target namespace shared across goals, actions, revisions and projects."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def lock_target(conn: AsyncConnection, target: str) -> None:
    # Serializes claims including the initially absent row. A hash collision only
    # delays another transaction; uniqueness is on the original target string.
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:target, 5))"), {"target": target}
    )


async def acquire(conn: AsyncConnection, target: str, action_id: UUID) -> int | None:
    fence: int | None = await conn.scalar(
        text("""
        INSERT INTO executor.resource_claims(resource_key, action_id, fence)
        VALUES (:target, :action, nextval('executor.fences'))
        ON CONFLICT DO NOTHING RETURNING fence
        """),
        {"target": target, "action": action_id},
    )
    return fence


async def disposition(
    conn: AsyncConnection, target: str, action_id: UUID, fence: int, *, release: bool
) -> None:
    # A late result cannot release or quarantine another attempt's resource.
    statement = (
        "DELETE FROM executor.resource_claims"
        if release
        else "UPDATE executor.resource_claims SET quarantined=true"
    )
    changed = await conn.scalar(
        text(
            statement
            + """
        WHERE resource_key=:target AND action_id=:action AND fence=:fence
        RETURNING fence
        """
        ),
        {"target": target, "action": action_id, "fence": fence},
    )
    if changed is None:
        raise RuntimeError("MISSING_RESOURCE_CLAIM")
