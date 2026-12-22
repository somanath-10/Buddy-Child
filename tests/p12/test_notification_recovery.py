"""Alerts outlast a short outage, and a second approval of one action is announced."""

import asyncio
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from p05_support import advance, create_action, decide
from security.test_executor_concurrency import Counted, run
from test_notifications import (  # noqa: F401
    _create_question,
    _rows,
    notice_database,
    register,
    worker,
)

from integrations.fake_provider import FakeMode

pytestmark = [pytest.mark.integration, pytest.mark.gate("P12-T07")]


@pytest.fixture
def resources(notice_database):  # noqa: F811
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0023_workflow_recovery")
    return notice_database


def test_retries_are_spread_over_minutes(resources):
    db = resources[0]
    register(db, "phone_push")
    _create_question(db)
    waits = []

    async def scenario():
        async with worker(resources, offline=True) as notifier:
            for attempt in (1, 2, 3):
                await notifier.once("P0")
                row = _rows(
                    db,
                    """SELECT state,attempt,error_code,extract(epoch FROM retry_at-clock_timestamp())
                       FROM notifier.deliveries WHERE channel='phone_push'""",
                )[0]
                assert row[1] == attempt
                waits.append(row)
                await notifier.once("P0")  # Not due yet.
                assert _rows(
                    db, "SELECT attempt FROM notifier.deliveries WHERE channel='phone_push'"
                ) == [(attempt,)]
                with connect(db.admin) as conn:
                    conn.execute(
                        """UPDATE notifier.deliveries SET retry_at=clock_timestamp()
                           WHERE state='RETRY_WAIT'"""
                    )

    asyncio.run(scenario())
    assert [w[0] for w in waits] == ["RETRY_WAIT", "RETRY_WAIT", "FAILED"]
    assert 25 < waits[0][3] < 47 and 595 < waits[1][3] < 617
    assert waits[2][2] == "EXHAUSTED"


def test_second_approval_gets_its_own_alert_once(action_database):
    db = action_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0023_workflow_recovery")
    aid = create_action(db, approved=True)
    provider = Counted(db, FakeMode.DEFINITE_FAILURE)
    assert run(db, provider, lambda service: service.execute(str(aid))) == "FAILED_DEFINITE"
    [(goal,)] = _rows(db, "SELECT goal_id FROM policy.action_proposals")

    def alerts():
        return _rows(
            db,
            """SELECT subject_version FROM notifier.requests
               WHERE subject_kind='action_approval' ORDER BY 1""",
        )

    before = alerts()
    for _ in range(2):
        snapshot = asyncio.run(advance(db, goal))
        assert snapshot.wait_reason == "ACTION_APPROVAL" and snapshot.action_state == "APPROVED"
    assert len(alerts()) == len(before) + 1
    assert isinstance(decide(db, aid), UUID)
