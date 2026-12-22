"""A shadow diagnostic that can never finish must not hold the queue, and drops are visible."""

import asyncio
import logging
from datetime import UTC, timedelta
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from psycopg.types.json import Jsonb
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.shadow_observer.producer import ShadowProducer
from buddy.workflows.activities import GoalActivities

COMPLETE = "SELECT shadow.complete_context(%s,%s,'ABSTAIN',%s,5,%s)"


@pytest.fixture
def queued(github_database):
    db = github_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    goal = create_workflow_goal(db)

    async def plan():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            await GoalActivities(engine).load_plan(str(goal))
        finally:
            await engine.dispose()

    asyncio.run(plan())
    contexts = []
    with connect(db.admin) as conn:
        [stream] = conn.execute(
            """INSERT INTO learning.experience_streams(project_id) VALUES (%s)
               ON CONFLICT DO NOTHING RETURNING stream_id""",
            (db.project_a,),
        ).fetchone()
        for selection, when, strategy in conn.execute(
            """SELECT selection_id,selected_at,strategy_id FROM tasks.strategy_selections
               WHERE goal_id=%s ORDER BY task_id""",
            (goal,),
        ).fetchall():
            context = "context_" + uuid4().hex
            assert conn.execute(
                "SELECT shadow.submit_context(%s,%s,%s,%s)",
                (selection, context, when - timedelta(seconds=1), [strategy]),
            ).fetchone() == (True,)
            contexts.append(context)
    return db, stream, contexts


def abstain(context, stream, data_as_of):
    return Jsonb(
        {
            "schema_version": 2,
            "context_id": context,
            "advice_id": "advice_" + uuid4().hex,
            "learner_version": "beta_v1",
            "data_as_of": data_as_of.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "watermarks": [{"stream_id": stream, "seq": 1}],
            "mode": "L0",
            "abstain": True,
            "reason": "insufficient_data",
            "ranked": [],
        }
    )


def claim(conn):
    return conn.execute("SELECT context_id,fence FROM shadow.claim_context()").fetchone()


@pytest.mark.integration
@pytest.mark.gate("P10-T05")
def test_five_lost_leases_end_one_diagnostic_and_free_the_next(queued):
    db, _, (first, second) = queued
    with connect(db.admin, autocommit=True) as conn:
        for _ in range(5):
            assert claim(conn)[0] == first
            conn.execute(
                """UPDATE shadow.requests SET lease_until=clock_timestamp()-interval '1 second'
                   WHERE context_id=%s""",
                (first,),
            )
        assert claim(conn)[0] == second
        assert conn.execute(
            "SELECT status,prospective_eligible FROM shadow.observations WHERE context_id=%s",
            (first,),
        ).fetchone() == ("INVALID", False)


@pytest.mark.integration
@pytest.mark.gate("P10-T08")
@pytest.mark.parametrize(
    ("skew", "status"), [(1, "ABSTAIN"), (3600, "INVALID")], ids=["within-2s", "future"]
)
def test_clock_skew_is_tolerated_only_slightly(queued, skew, status):
    db, stream, _ = queued
    with connect(db.admin, autocommit=True) as conn:
        context, fence = claim(conn)
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        available = now + timedelta(seconds=skew)
        body = abstain(context, stream, now - timedelta(minutes=1))
        assert conn.execute(COMPLETE, (context, fence, body, available)).fetchone() == (True,)
        assert conn.execute(
            """SELECT status,advice IS NOT NULL,prospective_eligible FROM shadow.observations
               WHERE context_id=%s""",
            (context,),
        ).fetchone() == (status, status == "ABSTAIN", False)


@pytest.mark.unit
@pytest.mark.gate("P10-T09")
def test_producer_reports_changed_totals_without_identities(caplog):
    producer = ShadowProducer(object(), capacity=1)
    with caplog.at_level(logging.INFO):
        producer.report()
        assert not caplog.records
        producer.accepted = 3
        producer.report()
        producer.report()
        producer.dropped = 2
        producer.report()
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("INFO", "SHADOW_PRODUCER accepted=3 dropped=0"),
        ("WARNING", "SHADOW_PRODUCER accepted=3 dropped=2"),
    ]
