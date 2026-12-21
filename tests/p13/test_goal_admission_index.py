"""Exact gateway admission query against settled synthetic project history."""

import asyncio

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.goals.repository import _PROJECT_OUTSTANDING_QUERY, PROJECT_OUTSTANDING_CAP

pytestmark = [pytest.mark.gate("P13-T04"), pytest.mark.integration]


def index_names(plan):
    if "Index Name" in plan:
        yield plan["Index Name"]
    for child in plan.get("Plans", ()):
        yield from index_names(child)


def test_admission_index_upgrade_uses_active_history_only(workflow_database, record_property):
    db = workflow_database
    migration = Config(str(ROOT / "alembic.ini"))
    command.upgrade(migration, "0019_draft_request_keys")
    with connect(db.admin) as conn:
        conn.execute("""
            INSERT INTO conversation.intent_drafts
                (id, project_id, actor_id, intent, criteria, constraints, ambiguities, status)
            SELECT gen_random_uuid(), m.project_id, m.actor_id, 'explain', '[]', '{}', '[]', 'COMMITTED'
            FROM identity.memberships m CROSS JOIN generate_series(1, 2000)
        """)
        conn.execute("""
            INSERT INTO goals.goals
                (id, project_id, actor_id, draft_id, draft_version, draft_digest,
                 intent, criteria, constraints, status)
            SELECT gen_random_uuid(), project_id, actor_id, id, 1, repeat('0', 64),
                   intent, criteria, constraints,
                   CASE row_number() OVER (PARTITION BY project_id ORDER BY id)
                     WHEN 1 THEN 'COMMITTED'
                     WHEN 2 THEN 'UNCERTAIN'
                     WHEN 3 THEN 'CANCEL_REQUESTED'
                     WHEN 4 THEN 'REQUIRES_REVIEW'
                     ELSE 'COMPLETED' END
            FROM conversation.intent_drafts
        """)
        conn.execute("ANALYZE goals.goals")

    async def inspect():
        # Query the real PostgreSQL plan as the gateway, without timing targets or
        # overrides to force a specific plan. Explain the same SQL the hot path uses.
        engine = create_async_engine(db.gateway.url(), hide_parameters=True)
        args = {"project": db.project_a, "cap": PROJECT_OUTSTANDING_CAP}
        try:
            async with engine.connect() as conn:
                result = await conn.scalar(text(_PROJECT_OUTSTANDING_QUERY), args)
                plan = await conn.scalar(
                    text("EXPLAIN (FORMAT JSON) " + _PROJECT_OUTSTANDING_QUERY), args
                )
                return result, set(index_names(plan[0]["Plan"]))
        finally:
            await engine.dispose()

    new_index = "goal_outstanding_by_project"
    before, before_indexes = asyncio.run(inspect())
    command.upgrade(migration, "0020_active_goal_admission")
    after, after_indexes = asyncio.run(inspect())
    assert before == after == 3
    assert new_index not in before_indexes and new_index in after_indexes
    command.downgrade(migration, "0019_draft_request_keys")
    rolled_back, rolled_back_indexes = asyncio.run(inspect())
    assert rolled_back == before and new_index not in rolled_back_indexes
    record_property("goal_admission_exact_predicate_used_active_index", True)
    record_property("goal_admission_count_after_index_rollback", rolled_back)
