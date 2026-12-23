"""Disposable P05 fixture: use the real owner API and trusted Activities, no provider."""

import asyncio
from uuid import UUID, uuid4

from conftest import create_workflow_goal, workflow_auth
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import TaskRequest


def scoped(db, owner="a"):
    return {
        "headers": workflow_auth(db, owner),
        "params": {"project_id": str(db.project_a if owner == "a" else db.project_b)},
    }


def command(preview, decision="approve"):
    action = preview["action"]
    return {
        "schema_version": 2,
        "approval_id": str(uuid4()),
        "action_id": action["action_id"],
        "action_hash": preview["action_hash"],
        "project_id": action["project_id"],
        "actor_scope_id": action["actor_scope_id"],
        "expected_version": preview["version"],
        "policy_version": preview["policy_version"],
        "expires_at": preview["expires_at"],
        "decision": decision,
    }


async def advance(db, goal_id, *, prepare=False):
    gid = str(goal_id)
    engine = create_async_engine(db.worker.url())
    try:
        acts = GoalActivities(engine, fixture=FixtureBehavior(fake_publish=True))
        if prepare:
            await acts.load_plan(gid)
            for key in ("inspect", "verify"):
                assert (await acts.run_task(TaskRequest(gid, 1, key))).verified
        return await acts.refresh_goal(gid)
    finally:
        await engine.dispose()


def create_action(db, owner="a", approved=False):
    goal_id = create_workflow_goal(db, owner)
    snapshot = asyncio.run(advance(db, goal_id, prepare=True))
    assert snapshot.wait_reason == "ACTION_APPROVAL"
    assert snapshot.action_state == "NEEDS_APPROVAL"
    action_id = UUID(snapshot.action_id)
    if approved:
        decide(db, action_id, owner=owner)
    return action_id


def decide(db, action_id, decision="approve", owner="a", *, full=False):
    path = f"/api/v1/actions/{action_id}"
    with TestClient(create_app(db.settings, db.gateway)) as client:
        options = scoped(db, owner)
        response = client.get(path, **options)
        assert response.status_code == 200, response.text
        view = response.json()
        data = command(view, decision)
        options["headers"]["Idempotency-Key"] = str(uuid4())
        route = "revoke" if decision == "revoke" else "approval"
        response = client.post(f"{path}/{route}", json=data, **options)
        assert response.status_code == 202, response.text
    if decision == "approve":
        asyncio.run(advance(db, view["action"]["goal_id"]))
    return response.json() if full else UUID(response.json()["approval_id"])
