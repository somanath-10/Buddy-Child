"""Owner and Executor principals revalidate the same immutable publication identities."""

import asyncio
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from conftest import connect
from p05_support import command, scoped
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p08_support import publication
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.policy.canonical import action_hash, expected_receipt, parse_action
from buddy.policy.engine import Outcome, evaluate, github_action, load_context
from buddy.policy.service import propose
from buddy.workflows.contracts import FinishRequest
from integrations.github.write_adapter import GitWriteAdapter

pytestmark = [pytest.mark.security, pytest.mark.integration]


def submit(client, db, data, *, owner="a"):
    options = scoped(db, owner)
    options["headers"]["Idempotency-Key"] = str(uuid4())
    return client.post(f"/api/v1/actions/{data['action_id']}/approval", json=data, **options)


@pytest.mark.gate("P08-T01")
def test_p08_t01_unapproved_or_disabled_action_never_calls_adapter(
    github_database, encrypted_blobs, record_property
):
    db = github_database

    async def exercise():
        adapter = GitWriteAdapter(db.provider.url())
        adapter.execute = AsyncMock(wraps=adapter.execute)
        async with publication(db, encrypted_blobs, github=adapter) as p:
            goal = await p.create()
            key = await p.propose(goal)
            view = p.preview(key)
            branch = parse_action(view["action"])
            assert branch.payload.operation == "github.publish_branch"
            assert action_hash(branch) == view["action_hash"]
            other = github_action(
                project_id=db.project_a,
                actor_id=UUID(branch.actor_scope_id),
                goal_id=goal,
                revision=1,
                operation="github.create_pull_request",
            )
            worker = create_async_engine(db.worker.url(), hide_parameters=True)
            try:
                async with worker.begin() as conn:
                    # Merely preparing or approving the branch is insufficient proof of effect.
                    assert evaluate(other, await load_context(conn, other)).outcome is Outcome.DENY
                    scoped_authority = await load_context(conn, branch)
                    assert evaluate(branch, scoped_authority).outcome is Outcome.NEEDS_APPROVAL
            finally:
                await worker.dispose()
            with p._api() as client:
                assert client.get(f"/api/v1/actions/{key}", **scoped(db, "b")).status_code == 404
                for update in ({"repository_id": "demo-b"}, {"commit_sha": "9" * 40}):
                    payload = branch.payload.model_copy(update=update)
                    changed_hash = action_hash(branch.model_copy(update={"payload": payload}))
                    assert (
                        submit(
                            client, db, command(view) | {"action_hash": changed_hash}
                        ).status_code
                        == 409
                    )
                assert submit(client, db, command(view) | {"branch": "main"}).status_code == 422
            assert await p.executor.execute(str(key)) == "DENIED"
            assert await p.propose(goal, approve=True) == key
            with connect(db.admin) as conn:
                conn.execute(
                    "UPDATE policy.settings SET enabled=false WHERE project_id=%s", (db.project_a,)
                )
            assert await p.executor.execute(str(key)) == "DENIED"
            adapter.execute.assert_not_awaited()
            with connect(db.admin) as conn:
                assert conn.execute("""
                    SELECT (SELECT count(*) FROM policy.approvals),
                       (SELECT count(*) FROM executor.action_ledger),
                       (SELECT count(*) FROM fake_provider.github_effects)
                """).fetchone() == (1, 0, 0)
            record_property("protected_adapter_calls", adapter.execute.await_count)

    asyncio.run(exercise())


@pytest.mark.gate("P08-T04")
def test_p08_t04_pr_has_distinct_approval_and_invalidates_changed_text(
    github_database, encrypted_blobs, record_property
):
    db = github_database

    async def exercise():
        async with publication(db, encrypted_blobs) as p:
            goal = await p.create()
            branch = await p.propose(goal, approve=True)
            assert await p.executor.execute(str(branch)) == "SUCCEEDED"
            key = await p.propose(goal)
            view = p.preview(key)
            first = p.preview(branch)
            action = parse_action(view["action"])
            assert key != branch and view["state"] == "NEEDS_APPROVAL"
            assert action.payload.operation == "github.create_pull_request"
            assert action.payload.head_sha == first["action"]["payload"]["commit_sha"]
            assert str(key) in action.payload.body
            with p._api() as client:
                receipt = client.get(f"/api/v1/actions/{branch}/receipt", **scoped(db)).json()
                assert receipt["state"] == "SUCCEEDED" and receipt[
                    "receipt_digest"
                ] == expected_receipt(parse_action(first["action"]))
                for changed in (
                    {"action_hash": first["action_hash"]},
                    {"policy_version": view["policy_version"] + 1},
                    {"expires_at": "2020-01-01T00:00:00Z"},
                ):
                    assert submit(client, db, command(view) | changed).status_code == 409
            assert await p.executor.execute(str(key)) == "DENIED"
            assert await p.propose(goal, approve=True) == key
            payload = action.payload.model_copy(update={"title": "Alternate text"})
            replacement = action.model_copy(update={"payload": payload})
            worker = create_async_engine(db.worker.url(), hide_parameters=True)
            try:
                async with worker.begin() as conn:
                    rejected = await propose(conn, action=replacement)
                    assert rejected.state == "INVALIDATED" and rejected.action == action
                    assert rejected.action_hash == view["action_hash"] != action_hash(replacement)
            finally:
                await worker.dispose()
            assert await p.executor.execute(str(key)) == "DENIED"
            assert p.preview(key)["state"] == "INVALIDATED"
            assert (
                await p.activities.finish_goal(FinishRequest(str(goal), 1, "FAILED")) == "PARTIAL"
            )
            with connect(db.admin) as conn:
                assert conn.execute("""
                    SELECT operation,action_id FROM fake_provider.github_effects
                """).fetchall() == [("github.publish_branch", branch)]
                assert conn.execute(
                    "SELECT count(DISTINCT action_id) FROM policy.approvals"
                ).fetchone() == (2,)
            record_property("distinct_approved_action_ids", 2)
            record_property("pr_writes_after_text_change", 0)

    asyncio.run(exercise())


@pytest.mark.gate("P08-T04")
def test_p08_t04_approved_pr_expires_before_dispatch(
    github_database, encrypted_blobs, record_property
):
    db = github_database

    async def exercise():
        adapter = GitWriteAdapter(db.provider.url())
        adapter.execute = AsyncMock(wraps=adapter.execute)
        async with publication(db, encrypted_blobs, github=adapter) as p:
            goal = await p.create()
            branch = await p.propose(goal, approve=True)
            assert await p.executor.execute(str(branch)) == "SUCCEEDED"
            pull = await p.propose(goal)
            decision = command(p.preview(pull))
            with p._api() as client:
                with connect(db.admin) as conn:
                    deadline = conn.execute(
                        "SELECT clock_timestamp()+interval '2 seconds'"
                    ).fetchone()[0]
                decision["expires_at"] = deadline.isoformat()
                response = submit(client, db, decision)
                assert response.status_code == 202 and response.json()["state"] == "APPROVED"
            # A genuine current grant releases the artifact check; no SQL timestamps
            # are modified. Let the server clock cross its exact earlier deadline.
            snapshot = await p.activities.refresh_goal(str(goal))
            assert snapshot.action_id == str(pull) and snapshot.action_state == "APPROVED"
            with connect(db.admin) as conn:
                remaining = conn.execute(
                    "SELECT extract(epoch FROM %s-clock_timestamp())", (deadline,)
                ).fetchone()[0]
            await asyncio.sleep(max(0, float(remaining)) + 0.05)
            assert await p.executor.execute(str(pull)) == "DENIED"
            assert adapter.execute.await_count == 1
            assert (
                await p.activities.finish_goal(FinishRequest(str(goal), 1, "EXPIRED")) == "PARTIAL"
            )
            assert p.preview(pull)["state"] == "EXPIRED"
            with connect(db.admin) as conn:
                assert conn.execute(
                    "SELECT action_id FROM fake_provider.github_effects"
                ).fetchall() == [(branch,)]
            record_property("expired_grant_no_additional_call", True)

    asyncio.run(exercise())
