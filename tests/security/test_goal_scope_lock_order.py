"""A publication opt-in that commits while a goal transaction waits forces a retry."""

import asyncio

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.exceptions import ApplicationError

from buddy.goals.workflow import locked_goal

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P05-T04")]


def waiting_for_lock(db) -> bool:
    with connect(db.admin, autocommit=True) as conn:
        return bool(
            conn.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE usename='buddy_workflow_worker' AND wait_event_type='Lock'"
            ).fetchone()[0]
        )


def test_late_publication_opt_in_never_skips_the_scope_lock(workflow_database, workflow_goal):
    db, goal = workflow_database, workflow_goal
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0006_policy_executor")

    async def scenario():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        admin = await asyncio.to_thread(connect, db.admin)
        try:
            # Another transaction holds the goal and pins publication.
            await asyncio.to_thread(
                admin.execute, "SELECT 1 FROM goals.goals WHERE id=%s FOR NO KEY UPDATE", (goal,)
            )
            await asyncio.to_thread(
                admin.execute, "INSERT INTO goals.fixture_publish_requirements VALUES (%s)", (goal,)
            )

            async def enter():
                async with locked_goal(engine, str(goal)) as state:
                    return state.requires_publish

            task = asyncio.create_task(enter())
            for _ in range(100):
                if await asyncio.to_thread(waiting_for_lock, db):
                    break
                await asyncio.sleep(0.05)
            else:
                pytest.fail("worker never waited for the goal lock")
            await asyncio.to_thread(admin.commit)
            with pytest.raises(ApplicationError, match="GOAL_SCOPE_LOCK_RETRY") as raised:
                await task
            assert raised.value.type == "TRANSIENT" and not raised.value.non_retryable
            # The retry finds the committed opt-in before the goal lock.
            assert await enter() is True
        finally:
            await asyncio.to_thread(admin.close)
            await engine.dispose()

    asyncio.run(scenario())
