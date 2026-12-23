"""A delivered run that Temporal no longer has is reviewed once it cannot be alive, with a reason."""

import asyncio
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.service import RPCError, RPCStatusCode

from buddy.workflows import reconcile
from buddy.workflows.contracts import TASK_QUEUE, start_command_id
from buddy.workflows.reconcile import FinalizationReconciler

pytestmark = [pytest.mark.integration, pytest.mark.chaos, pytest.mark.gate("P04-T12")]


class Missing:
    """A Temporal client that has no record of any run, or cannot be reached."""

    def __init__(self, status: RPCStatusCode = RPCStatusCode.NOT_FOUND) -> None:
        self.status = status
        self.described = 0

    def get_workflow_handle(self, *_args, **_kwargs):
        client = self

        class Handle:
            async def describe(self, **_kwargs):
                client.described += 1
                raise RPCError("missing", client.status, b"")

        return Handle()


@pytest.fixture
def delivered(workflow_database, workflow_goal, monkeypatch):
    db, goal = workflow_database, workflow_goal
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0030_workflow_review_reasons")
    run = str(uuid4())
    with connect(db.admin) as conn:
        assert (
            conn.execute(
                """UPDATE workflow_bridge.deliveries
                   SET run_id=%s, delivered_at=clock_timestamp()-interval '1 hour'
                   WHERE goal_id=%s AND signal_kind IS NULL""",
                (run, goal),
            ).rowcount
            == 1
        )
    monkeypatch.setattr(reconcile, "_POLL_SECONDS", 0)
    monkeypatch.setattr(reconcile, "_MISSING_GRACE_SECONDS", 0.0)
    return db, goal, run


def goal_state(db, goal):
    with connect(db.admin) as conn:
        status = conn.execute("SELECT status FROM goals.goals WHERE id=%s", (goal,)).fetchone()[0]
        reasons = conn.execute(
            """SELECT r.run_id, r.reason, a.event FROM goals.review_reasons r
               LEFT JOIN audit.audit_events a ON a.trace_id=r.trace_id AND a.target_id=r.goal_id
               WHERE r.goal_id=%s""",
            (goal,),
        ).fetchall()
    return status, reasons


def poll(db, client, times):
    async def scenario():
        engine = create_async_engine(db.relay.url(), hide_parameters=True)
        reconciler = FinalizationReconciler(engine, client, TASK_QUEUE)  # type: ignore[arg-type]
        try:
            for _ in range(times):
                await reconciler.poll()
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def age(db, goal, interval):
    with connect(db.admin) as conn:
        conn.execute(
            """UPDATE workflow_bridge.deliveries SET delivered_at=clock_timestamp()-%s::interval
               WHERE goal_id=%s AND signal_kind IS NULL""",
            (interval, goal),
        )


def test_purged_run_is_reviewed_only_when_it_cannot_still_be_alive(delivered):
    db, goal, run = delivered
    before = goal_state(db, goal)
    assert before[1] == []
    client = Missing()
    # A young missing run is more likely a wrong namespace than a purge: never reviewed.
    poll(db, client, 4)
    assert client.described == 4 and goal_state(db, goal) == before

    age(db, goal, "95 hours")
    poll(db, client, 3)
    assert goal_state(db, goal) == before

    age(db, goal, "97 hours")
    # Fewer sightings than required: still deferred, whatever its age.
    poll(db, Missing(), 2)
    assert goal_state(db, goal) == before
    poll(db, Missing(), 3)
    assert goal_state(db, goal) == (
        "REQUIRES_REVIEW",
        [(run, "NOT_FOUND", "goal_finalization_unconfirmed")],
    )


def test_unreachable_temporal_is_never_a_missing_run(delivered):
    db, goal, _ = delivered
    age(db, goal, "200 hours")
    before = goal_state(db, goal)
    for status in (RPCStatusCode.UNAVAILABLE, RPCStatusCode.PERMISSION_DENIED):
        poll(db, Missing(status), 5)
    assert goal_state(db, goal) == before


def test_closed_reason_is_recorded_and_unreadable_to_runtime_roles(delivered):
    db, goal, run = delivered
    command_id = UUID(start_command_id(str(goal)))
    with connect(db.relay) as conn:
        assert conn.execute(
            "SELECT workflow_bridge.require_review(%s,%s,%s,%s)",
            (goal, run, command_id, "TERMINATED"),
        ).fetchone() == (True,)
        # One receipt: a later review of the same goal changes nothing.
        assert conn.execute(
            "SELECT workflow_bridge.require_review(%s,%s,%s,%s)",
            (goal, run, command_id, "FAILED"),
        ).fetchone() == (False,)
    assert goal_state(db, goal) == (
        "REQUIRES_REVIEW",
        [(run, "TERMINATED", "goal_finalization_unconfirmed")],
    )
    for identity in (db.relay, db.gateway, db.worker):
        with connect(identity, autocommit=True) as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT 1 FROM goals.review_reasons")


def test_rollback_restores_the_previous_review_policy(delivered):
    db, goal, run = delivered
    age(db, goal, "200 hours")
    command.downgrade(Config(str(ROOT / "alembic.ini")), "0028_notification_read_audit")
    command_id = UUID(start_command_id(str(goal)))
    with connect(db.relay) as conn:
        assert conn.execute(
            "SELECT workflow_bridge.require_review(%s,%s,%s,%s)",
            (goal, run, command_id, "NOT_FOUND"),
        ).fetchone() == (False,)
        assert conn.execute(
            "SELECT workflow_bridge.require_review(%s,%s,%s,%s)",
            (goal, run, command_id, "TIMED_OUT"),
        ).fetchone() == (True,)
    # The evidence table survives a rollback; the old policy just stops writing it.
    assert goal_state(db, goal) == ("REQUIRES_REVIEW", [])
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0030_workflow_review_reasons")
