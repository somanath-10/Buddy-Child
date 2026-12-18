"""Replaying an already fulfilled decision doesn't reopen or downgrade the action."""

import asyncio
from uuid import uuid4

import pytest
from conftest import connect
from fastapi.testclient import TestClient
from p05_support import advance, command, create_action, scoped
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.workflows.activities import GoalActivities
from buddy.workflows.contracts import FinishRequest
from executor.service import Executor
from integrations.fake_provider import FakeProvider


@pytest.mark.integration
@pytest.mark.security
@pytest.mark.gate("P05-T02")
@pytest.mark.gate("P05-T09")
def test_exact_approval_replay_is_historical_after_verified_effect(action_database):
    db = action_database
    # Replaying after the final authorized attempt used to invalidate the
    # proposal before the workflow could verify it and complete the goal.
    with connect(db.admin) as conn:
        conn.execute(
            "UPDATE policy.settings SET max_attempts=1 WHERE project_id=%s", (db.project_a,)
        )
    action = create_action(db)
    path = f"/api/v1/actions/{action}"
    with TestClient(create_app(db.settings, db.gateway)) as client:
        options = scoped(db)
        preview = client.get(path, **options).json()
        decision = command(preview)
        goal = preview["action"]["goal_id"]
        key = str(uuid4())

        def submit(data, idempotency_key=key, owner="a"):
            params = scoped(db, owner)
            params["headers"]["Idempotency-Key"] = idempotency_key
            return client.post(path + "/approval", json=data, **params)

        approval = submit(decision)
        assert approval.status_code == 202, approval.text

        async def execute():
            assert (await advance(db, goal)).action_state == "APPROVED"
            engine = create_async_engine(db.executor.url())
            try:
                executor = Executor(engine, FakeProvider(db.provider.url()))
                assert await executor.execute(str(action)) == "SUCCEEDED"
            finally:
                await engine.dispose()

        async def finish():
            engine = create_async_engine(db.worker.url())
            try:
                activities = GoalActivities(engine)
                return await activities.finish_goal(FinishRequest(goal, 1, "VERIFY"))
            finally:
                await engine.dispose()

        def assert_unchanged():
            # Exact replay returns the original decision, not another signal.
            replay = submit(decision)
            assert replay.status_code == 202, replay.text
            assert replay.json() == approval.json()
            assert submit(decision, idempotency_key=str(uuid4())).status_code == 409
            assert submit({**decision, "action_hash": "0" * 64}).status_code == 409
            other = {**decision, "project_id": str(db.project_b)}
            assert submit(other, owner="b").status_code == 404
            current = client.get(path, **options).json()
            assert (current["state"], current["version"]) == ("APPROVED", 2)
            assert client.get(path + "/receipt", **options).json()["state"] == "SUCCEEDED"

        asyncio.run(execute())
        assert_unchanged()
        assert asyncio.run(finish()) == "COMPLETED"
        assert_unchanged()

    with connect(db.admin) as conn:
        assert conn.execute(
            """SELECT (SELECT count(*) FROM policy.approvals),
                      (SELECT count(*) FROM workflow_bridge.deliveries WHERE signal_kind='approval'),
                      (SELECT count(*) FROM executor.action_attempts),
                      (SELECT count(*) FROM fake_provider.effects)"""
        ).fetchone() == (1, 1, 1, 1)
