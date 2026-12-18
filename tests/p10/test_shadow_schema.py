"""Disposable PostgreSQL exercise of phase-10 diagnostic-only authority."""

import asyncio
import secrets
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from psycopg import sql
from psycopg.types.json import Jsonb
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.workflows.activities import GoalActivities
from common.advice import validate_request

pytestmark = [pytest.mark.integration, pytest.mark.security]


@pytest.mark.gate("P10-T07")
@pytest.mark.gate("P10-T08")
@pytest.mark.gate("P10-T09")
@pytest.mark.gate("P10-T10")
def test_shadow_sql_only_scoped_operations_with_fences_and_prior_snapshot(
    github_database, record_property
):
    db = github_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0012_shadow_observation")
    goal = create_workflow_goal(db)

    async def prepare():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            await GoalActivities(engine).load_plan(str(goal))
        finally:
            await engine.dispose()

    asyncio.run(prepare())

    def local_login(role):
        password = secrets.token_hex(32)
        with connect(db.admin) as conn:
            conn.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
        return db.admin.model_copy(update={"user": role, "password": SecretStr(password)})

    producer = local_login("buddy_shadow_submitter")
    observer = local_login("buddy_shadow_observer")
    with connect(db.admin) as conn:
        conn.execute("UPDATE shadow.queue_limits SET max_pending=1")
        [own_stream] = conn.execute(
            "INSERT INTO learning.experience_streams(project_id) VALUES (%s) RETURNING stream_id",
            (db.project_a,),
        ).fetchone()
        [foreign_stream] = conn.execute(
            "INSERT INTO learning.experience_streams(project_id) VALUES (%s) RETURNING stream_id",
            (db.project_b,),
        ).fetchone()
        [actor] = conn.execute("SELECT actor_id FROM goals.goals WHERE id=%s", (goal,)).fetchone()
        [
            (first_selection, first_time, first_strategy),
            (second_selection, second_time, second_strategy),
        ] = conn.execute(
            """
            SELECT selection_id, selected_at, strategy_id FROM tasks.strategy_selections
            WHERE goal_id=%s ORDER BY task_id
            """,
            (goal,),
        ).fetchall()
    first = "context_" + uuid4().hex
    second = "context_" + uuid4().hex
    first_as_of = first_time - timedelta(seconds=1)
    second_as_of = second_time - timedelta(seconds=1)
    submit = "SELECT shadow.submit_context(%s,%s,%s,%s)"
    with connect(producer) as conn:
        assert conn.execute(
            submit, (first_selection, first, first_time + timedelta(seconds=1), [first_strategy])
        ).fetchone() == (False,)
        assert conn.execute(
            submit, (first_selection, first, first_as_of, [first_strategy])
        ).fetchone() == (True,)
        assert conn.execute(
            submit, (first_selection, first, first_as_of, [first_strategy])
        ).fetchone() == (True,)
        assert conn.execute(
            submit, (second_selection, second, second_as_of, [second_strategy])
        ).fetchone() == (False,)
    with connect(observer) as conn:
        context, fence, request = conn.execute("SELECT * FROM shadow.claim_context()").fetchone()
        assert context == first and "selection_id" not in request and "goal_id" not in request
        assert validate_request(request) == request
        assert conn.execute("SELECT * FROM shadow.claim_context()").fetchall() == []
    with connect(db.admin) as conn:
        conn.execute(
            "UPDATE shadow.requests SET lease_until=clock_timestamp()-interval '1 second' "
            "WHERE context_id=%s",
            (first,),
        )
    with connect(observer) as conn:
        [(_, current_fence, _)] = conn.execute("SELECT * FROM shadow.claim_context()").fetchall()
        assert fence != current_fence

        def score(context, allowed):
            return {
                "schema_version": 2,
                "context_id": context,
                "advice_id": "advice_" + uuid4().hex,
                "learner_version": "beta_v1",
                "data_as_of": "2026-01-01T01:00:00Z",
                "watermarks": [{"stream_id": own_stream, "seq": 20}],
                "mode": "L0",
                "abstain": False,
                "reason": "none",
                "ranked": [
                    {
                        "strategy_id": allowed,
                        "trials": 20,
                        "successes": 18,
                        "posterior_mean": 19 / 22,
                        "interval_95_low": 0.7,
                        "interval_95_high": 0.97,
                    }
                ],
            }

        complete = "SELECT shadow.complete_context(%s,%s,%s,%s,%s,%s)"
        body = score(first, first_strategy)
        assert conn.execute(
            complete, (first, fence, "ADVICE", Jsonb(body), 20, first_time)
        ).fetchone() == (False,)
        assert conn.execute(
            complete,
            (
                first,
                current_fence,
                "ADVICE",
                Jsonb({**body, "owner_prompt": "sentinel"}),
                20,
                first_time,
            ),
        ).fetchone() == (False,)
        missing_watermark = {**body, "watermarks": []}
        assert conn.execute(
            complete, (first, current_fence, "ADVICE", Jsonb(missing_watermark), 20, first_time)
        ).fetchone() == (False,)
        wrong_counts = {**body, "ranked": [{**body["ranked"][0], "successes": 21}]}
        assert conn.execute(
            complete, (first, current_fence, "ADVICE", Jsonb(wrong_counts), 20, first_time)
        ).fetchone() == (False,)
        assert conn.execute(
            complete, (first, current_fence, "ADVICE", Jsonb(body), 20, first_time)
        ).fetchone() == (True,)
        assert conn.execute(
            complete, (first, current_fence, "ADVICE", Jsonb(body), 20, first_time)
        ).fetchone() == (False,)
    with connect(producer) as conn:
        assert conn.execute(
            submit, (second_selection, second, second_as_of, [second_strategy])
        ).fetchone() == (True,)
    with connect(observer) as conn:
        second_context, second_fence, second_request = conn.execute(
            "SELECT * FROM shadow.claim_context()"
        ).fetchone()
        assert validate_request(second_request)["context_id"] == second_context == second
        assert conn.execute(
            complete,
            (
                second,
                second_fence,
                "ADVICE",
                Jsonb(score(second, second_strategy)),
                20,
                second_as_of - timedelta(seconds=1),
            ),
        ).fetchone() == (True,)

    with connect(db.admin) as conn:
        assert conn.execute(
            "SELECT timing,prospective_eligible FROM shadow.observations WHERE context_id=%s",
            (first,),
        ).fetchone() == ("late", False)
        assert conn.execute(
            "SELECT timing,prospective_eligible FROM shadow.observations WHERE context_id=%s",
            (second,),
        ).fetchone() == ("prior_snapshot", True)
    # Even an authenticated observer may not attach another project's ranked
    # data to this goal. Replay on a freshly admitted disposable selection.
    another_goal = create_workflow_goal(db)

    async def prepare_another():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            await GoalActivities(engine).load_plan(str(another_goal))
        finally:
            await engine.dispose()

    asyncio.run(prepare_another())
    with connect(db.admin) as conn:
        selection, when, strategy = conn.execute(
            "SELECT selection_id,selected_at,strategy_id FROM tasks.strategy_selections"
            " WHERE goal_id=%s ORDER BY task_id LIMIT 1",
            (another_goal,),
        ).fetchone()
    context = "context_" + uuid4().hex
    with connect(producer) as conn:
        assert conn.execute(
            submit, (selection, context, when - timedelta(seconds=1), [strategy])
        ).fetchone() == (True,)
    with connect(observer) as conn:
        context, fence, _ = conn.execute("SELECT * FROM shadow.claim_context()").fetchone()
        other_body = {
            **score(context, strategy),
            "watermarks": [{"stream_id": foreign_stream, "seq": 20}],
        }
        assert conn.execute(
            complete, (context, fence, "ADVICE", Jsonb(other_body), 20, when - timedelta(seconds=2))
        ).fetchone() == (True,)
    with connect(db.admin) as conn:
        assert conn.execute(
            "SELECT status,advice,snapshot_available_at,prospective_eligible FROM shadow.observations"
            " WHERE context_id=%s",
            (context,),
        ).fetchone() == ("UNAVAILABLE", None, None, False)
    record_property("foreign_snapshot_details_persisted", 0)

    for role, query in (
        (producer, "SELECT * FROM shadow.claim_context()"),
        (producer, "SELECT * FROM shadow.requests"),
        (observer, "SELECT * FROM tasks.strategy_selections"),
        (observer, "SELECT * FROM shadow.requests"),
        (observer, "UPDATE shadow.observations SET prospective_eligible=true"),
        (observer, "UPDATE goals.goals SET status='COMPLETED'"),
        (db.worker, "SELECT * FROM shadow.observations"),
        (db.gateway, "SELECT * FROM shadow.claim_context()"),
    ):
        with connect(role) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(query)
    with connect(db.gateway) as conn:
        assert (
            conn.execute(
                "SELECT * FROM shadow.owner_records(%s,%s,%s)", (db.project_a, actor, goal)
            ).fetchall()
            == []
        )
    record_property("queue_capacity_drops", 1)
    record_property("direct_unauthorized_SQL_operations_denied", 8)
    record_property("late_snapshot_excluded", True)
    record_property("prior_snapshot_available", True)
