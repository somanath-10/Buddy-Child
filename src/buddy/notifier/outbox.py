from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def enqueue_question(
    conn: AsyncConnection, *, project_id: UUID, goal_id: UUID, question_id: UUID
) -> None:
    """Record an in-app reference on the question writer's transaction. No transport."""
    await conn.execute(
        text("""
            INSERT INTO notifier.outbox (id, project_id, goal_id, question_id, template, priority)
            VALUES (:id, :project, :goal, :question, 'owner_question', 'P0')
        """),
        {"id": uuid4(), "project": project_id, "goal": goal_id, "question": question_id},
    )


async def enqueue_approval(
    conn: AsyncConnection, *, project_id: UUID, goal_id: UUID, action_id: UUID
) -> None:
    """A fixed in-app prompt, never the payload and never a grant of authority."""
    await conn.execute(
        text("""
            INSERT INTO notifier.outbox (id, project_id, goal_id, action_id, template, priority)
            VALUES (:id, :project, :goal, :action, 'action_approval', 'P0')
        """),
        {"id": uuid4(), "project": project_id, "goal": goal_id, "action": action_id},
    )


async def renotify_approval(conn: AsyncConnection, action_id: UUID, version: int) -> None:
    """Alert once per reopened action version. The database checks it is truly reopened."""
    if await conn.scalar(
        text("SELECT to_regprocedure('notifier.reopen_approval(uuid,integer)') IS NOT NULL")
    ):
        await conn.execute(
            text("SELECT notifier.reopen_approval(:action,:version)"),
            {"action": action_id, "version": version},
        )
