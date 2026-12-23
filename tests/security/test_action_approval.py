"""P05 owner-side protocol against real PostgreSQL and distinct test principals."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from conftest import ROOT, connect, create_workflow_goal
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from p05_support import advance, command, create_action, scoped
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.policy import approvals, service
from buddy.policy.canonical import action_hash, parse_action
from buddy.workflows.activities import FixtureBehavior, GoalActivities

pytestmark = [pytest.mark.security, pytest.mark.integration]


@pytest.fixture
def db(action_database):
    return action_database


@pytest.fixture
def client(db):
    with TestClient(create_app(db.settings, db.gateway)) as client:
        yield client


def rows(db, query, *args):
    with connect(db.admin) as conn:
        return conn.execute(query, args).fetchall()


def preview(client, db, action_id):
    response = client.get(f"/api/v1/actions/{action_id}", **scoped(db))
    assert response.status_code == 200, response.text
    return response.json()


def submit(client, db, data, *, route="approval", owner="a", key="key-1", action_id=None):
    options = scoped(db, owner)
    options["headers"]["Idempotency-Key"] = key
    action_id = action_id or data["action_id"]
    return client.post(f"/api/v1/actions/{action_id}/{route}", json=data, **options)


def counts(db):
    return rows(
        db,
        """
        SELECT (SELECT count(*) FROM policy.approvals),
               (SELECT count(*) FROM workflow_bridge.deliveries WHERE signal_kind IN ('approval','revoke')),
               (SELECT count(*) FROM executor.action_ledger)
    """,
    )[0]


@pytest.mark.gate("P05-T02")
def test_p05_t02_exact_preview_signed_owner_version_and_expiry(client, db):
    aid = create_action(db)
    view = preview(client, db, aid)
    path = f"/api/v1/actions/{aid}"
    gid = view["action"]["goal_id"]
    listing = f"/api/v1/goals/{gid}/actions"
    assert client.get(listing, **scoped(db)).json() == {
        "items": [
            {
                "action_id": str(aid),
                "state": "NEEDS_APPROVAL",
                "version": 1,
                "plan_revision": 1,
                "action_hash": view["action_hash"],
            }
        ]
    }
    assert view["action_hash"] == action_hash(parse_action(view["action"]))
    assert view["action"]["payload"]["target_id"] == "demo-a"
    assert view["state"] == view["outcome"] == "NEEDS_APPROVAL"
    assert view["reason"] == "protected_fake_publish"
    assert rows(db, "SELECT priority,template,action_id FROM notifier.outbox") == [
        ("P0", "action_approval", aid)
    ]
    data = command(view)
    schema = json.loads((ROOT / "contracts/action-approval.schema.json").read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(data)
    for url in (path, listing):
        assert client.get(url, params=scoped(db)["params"]).status_code == 401
        assert client.get(url, **scoped(db, "b")).status_code == 404
    assert submit(client, db, {**data, "actor_scope_id": str(uuid4())}).status_code == 404
    assert (
        submit(client, db, {**data, "project_id": str(db.project_b)}, owner="b").status_code == 404
    )
    for change in (
        {"action_hash": "0" * 64},
        {"expected_version": 10000},
        {"expected_version": 2},
        {"policy_version": 2},
        {"project_id": str(db.project_b)},
        {"expires_at": "2001-01-01T00:00:00Z"},
        {"expires_at": "2999-01-01T00:00:00Z"},
    ):
        assert submit(client, db, {**data, **change}).status_code == 409
    for change in (
        {"decision": "yes"},
        {"decision": "revoke"},
        {"expected_version": True},
        {"schema_version": 2.0},
        {"schema_version": True},
        {"expires_at": 1999999999},
        {"expires_at": "2029-01-01T00:00:00"},
        {"actor_id": str(uuid4())},
        {"expires_at": "2029-01-01T00:00:00.1234567Z"},
        {"title": "other"},
        {"payload": {"target_id": "demo-b"}},
    ):
        assert submit(client, db, {**data, **change}).status_code == 422
    opts = scoped(db)
    assert client.post(path + "/approval", json=data, **opts).status_code == 422
    opts["headers"].update({"Idempotency-Key": "key-1", "Content-Type": "application/json"})
    duplicate = json.dumps(data)[:-1] + ',"decision":"approve"}'
    assert client.post(path + "/approval", content=duplicate, **opts).status_code == 422
    assert counts(db) == (0, 0, 0)
    result = submit(client, db, data)
    assert result.status_code == 202, result.text
    assert result.json() == {
        "approval_id": data["approval_id"],
        "action_id": str(aid),
        "state": "APPROVED",
        "version": 2,
    }
    assert submit(client, db, data).json() == result.json()
    assert counts(db) == (1, 1, 0)
    assert preview(client, db, aid) == {**view, "state": "APPROVED", "version": 2}


@pytest.mark.gate("P05-T02")
def test_p05_t02_atomic_notification_approval_and_revoke_rollback(client, db, monkeypatch):
    gid = create_workflow_goal(db)
    enqueue, append = service.enqueue_approval, approvals.append_signal

    async def notification_error(*args, **kwargs):
        await enqueue(*args, **kwargs)
        raise RuntimeError("notification fault")

    async def signal_error(*args, **kwargs):
        await append(*args, **kwargs)
        raise RuntimeError("signal fault")

    with monkeypatch.context() as m:
        m.setattr(service, "enqueue_approval", notification_error)
        with pytest.raises(RuntimeError, match="notification fault"):
            asyncio.run(advance(db, gid, prepare=True))
    assert rows(db, "SELECT 1 FROM policy.action_proposals") == []
    assert rows(db, "SELECT 1 FROM policy.policy_decisions") == []
    assert rows(db, "SELECT 1 FROM notifier.outbox") == []
    snapshot = asyncio.run(advance(db, gid))
    aid = UUID(snapshot.action_id)
    for n, (decision, route) in enumerate((("approve", "approval"), ("revoke", "revoke"))):
        before = preview(client, db, aid)
        data = command(before, decision)
        with monkeypatch.context() as m:
            m.setattr(approvals, "append_signal", signal_error)
            assert submit(client, db, data, route=route, key=route).status_code == 500
        assert counts(db) == (n, n, 0)
        assert preview(client, db, aid) == before
        assert submit(client, db, data, route=route, key=route).status_code == 202
    assert counts(db) == (2, 2, 0)


@pytest.mark.gate("P05-T03")
def test_p05_t03_cross_action_replay_and_distinct_revoke_event(client, db):
    first, second = create_action(db), create_action(db)
    approval = command(preview(client, db, first))
    approved_receipt = submit(client, db, approval)
    assert approved_receipt.status_code == 202
    # Approve and decline replies are unchanged; only a revoke reports the send state.
    assert set(approved_receipt.json()) == {"approval_id", "action_id", "state", "version"}
    assert submit(client, db, approval, action_id=second).status_code == 409
    assert (
        submit(client, db, {**approval, "action_id": str(second)}, key="other").status_code == 409
    )
    second_event = command(preview(client, db, second))
    second_event["approval_id"] = approval["approval_id"]
    assert submit(client, db, second_event, key="dup").status_code == 409
    approved = preview(client, db, first)
    assert submit(client, db, command(approved), key="retry").status_code == 409
    revoke = command(approved, "revoke")
    assert submit(client, db, approval, route="revoke", key="revoke").status_code == 422
    assert (
        submit(
            client,
            db,
            {**revoke, "approval_id": approval["approval_id"]},
            route="revoke",
            key="revoke",
        ).status_code
        == 409
    )
    response = submit(client, db, revoke, route="revoke", key="revoke")
    assert response.status_code == 202, response.text
    assert response.json()["state"] == "REVOKED"
    # No send was reserved or started, so the revoke stopped it before any effect.
    assert response.json()["effect_state"] == "NOT_STARTED"
    assert submit(client, db, revoke, route="revoke", key="revoke").json() == response.json()
    assert submit(client, db, approval).status_code == 409
    assert submit(client, db, command(preview(client, db, first)), key="again").status_code == 409
    assert preview(client, db, second)["state"] == "NEEDS_APPROVAL"
    assert rows(
        db,
        """
        SELECT d.signal_kind,c.subject_ref FROM workflow_bridge.command_outbox c
        JOIN workflow_bridge.deliveries d ON d.command_id=c.id
        WHERE d.signal_kind IS NOT NULL ORDER BY d.signal_kind
    """,
    ) == [("approval", UUID(approval["approval_id"])), ("revoke", UUID(revoke["approval_id"]))]
    assert rows(
        db, "SELECT event FROM audit.audit_events WHERE target_id=%s ORDER BY event", first
    ) == [("action_approved",), ("action_proposed",), ("action_revoked",), ("policy_decision",)]
    assert counts(db) == (2, 2, 0)


@pytest.mark.gate("P05-T04")
def test_p05_t04_ten_parallel_owner_approvals_only_one_winner(client, db):
    aid = create_action(db)
    view = preview(client, db, aid)
    requests = [command(view) for _ in range(10)]

    def attempt(data):
        return submit(client, db, data, key=data["approval_id"])

    with ThreadPoolExecutor(max_workers=10) as pool:
        responses = list(pool.map(attempt, requests))
    assert sorted(r.status_code for r in responses) == [202] + [409] * 9
    winner = next(i for i, r in enumerate(responses) if r.status_code == 202)
    assert attempt(requests[winner]).json() == responses[winner].json()
    assert counts(db) == (1, 1, 0)
    assert preview(client, db, aid)["version"] == 2


@pytest.mark.gate("P05-T08")
def test_p05_t08_decline_late_retry_and_shortened_owner_expiry(client, db):
    aid = create_action(db)
    before = preview(client, db, aid)
    decline = command(before, "decline")
    assert submit(client, db, decline).json()["state"] == "DENIED"
    assert submit(client, db, command(before), key="late").status_code == 409
    assert counts(db) == (1, 1, 0)
    aid = create_action(db)
    data = command(preview(client, db, aid))
    deadline = rows(db, "SELECT clock_timestamp()+interval '1 second'")[0][0]
    data["expires_at"] = deadline.isoformat()
    assert submit(client, db, data, key="short").status_code == 202
    active = preview(client, db, aid)
    assert datetime.fromisoformat(active["expires_at"]) == deadline
    rows(db, "SELECT pg_sleep_until(%s)", deadline)
    assert submit(client, db, data, key="short").status_code == 410
    assert preview(client, db, aid)["state"] == "EXPIRED"
    assert rows(
        db,
        "SELECT event FROM audit.audit_events WHERE target_id=%s AND event='action_expired'",
        aid,
    ) == [("action_expired",)]
    assert counts(db) == (2, 2, 0)


@pytest.mark.gate("P05-T09")
@pytest.mark.parametrize("changed", ["target", "revision"])
def test_p05_t09_same_id_different_effect_invalidates_current_grant(client, db, changed):
    aid = create_action(db, approved=True)
    original = preview(client, db, aid)
    raw = dict(original["action"])
    if changed == "target":
        raw["payload"] = {**raw["payload"], "target_id": "demo-b"}
    else:
        raw["plan_revision"] += 1

    async def repropose():
        engine = create_async_engine(db.worker.url())
        try:
            async with engine.begin() as conn:
                return await service.propose(conn, action=parse_action(raw))
        finally:
            await engine.dispose()

    changed_view = asyncio.run(repropose())
    assert changed_view.state == "INVALIDATED"
    assert changed_view.action_hash == original["action_hash"]
    assert preview(client, db, aid) == {**original, "state": "INVALIDATED", "version": 3}
    assert submit(client, db, command(original), key="changed").status_code == 410
    assert counts(db) == (1, 1, 0)


@pytest.mark.gate("P05-T12")
def test_p05_t12_answer_is_not_approval_and_policy_change_invalidates(client, db):
    gid = create_workflow_goal(db)

    async def ask():
        engine = create_async_engine(db.worker.url())
        try:
            acts = GoalActivities(
                engine, fixture=FixtureBehavior(fake_publish=True, ask_owner=True)
            )
            return await acts.load_plan(str(gid))
        finally:
            await engine.dispose()

    first = asyncio.run(ask())
    assert first.wait_reason == "QUESTION" and not first.action_id
    path = f"/api/v1/questions/{first.question_id}"
    question = client.get(path, **scoped(db)).json()
    answer = {
        "decision_digest": question["decision_digest"],
        "expected_version": 1,
        "response_kind": "choice",
        "choice_id": "continue",
    }
    options = scoped(db)
    options["headers"]["Idempotency-Key"] = "question"
    receipt = client.post(path + "/answer", json=answer, **options)
    assert receipt.status_code == 202
    wait = asyncio.run(advance(db, gid, prepare=True))
    assert wait.wait_reason == "ACTION_APPROVAL"
    aid = UUID(wait.action_id)
    assert submit(client, db, answer, action_id=aid).status_code == 422
    data = command(preview(client, db, aid))
    assert (
        submit(client, db, {**data, "approval_id": receipt.json()["answer_id"]}).status_code == 409
    )
    assert counts(db) == (0, 0, 0)
    with connect(db.admin) as conn:
        conn.execute(
            "UPDATE policy.settings SET policy_version=policy_version+1 WHERE project_id=%s",
            (db.project_a,),
        )
    assert submit(client, db, data).status_code == 410
    assert preview(client, db, aid)["state"] == "INVALIDATED"
    assert counts(db) == (0, 0, 0)


@pytest.mark.gate("P05-T05")
@pytest.mark.gate("P05-T07")
def test_p05_t05_scoped_receipt_distinguishes_unknown_and_verified_effect(client, db):
    from hashlib import sha256

    from executor.service import Executor
    from integrations.fake_provider import FakeMode, FakeProvider

    aid = create_action(db, approved=True)
    digest = preview(client, db, aid)["action_hash"]
    path = f"/api/v1/actions/{aid}/receipt"

    def read():
        result = client.get(path, **scoped(db))
        assert result.status_code == 200, result.text
        return result.json()

    base = {"action_id": str(aid), "action_hash": digest, "receipt_digest": None}
    assert read() == {**base, "state": "NOT_STARTED", "attempt_no": None, "updated_at": None}
    assert client.get(path, params=scoped(db)["params"]).status_code == 401
    assert client.get(path, **scoped(db, "b")).status_code == 404

    async def execute(reconcile):
        engine = create_async_engine(db.executor.url(), hide_parameters=True)
        try:
            service = Executor(
                engine, FakeProvider(db.provider.url(), FakeMode.COMMIT_THEN_TIMEOUT)
            )
            return await (service.reconcile(str(aid)) if reconcile else service.execute(str(aid)))
        finally:
            await engine.dispose()

    assert asyncio.run(execute(False)) == "UNKNOWN"
    unknown = read()
    assert datetime.fromisoformat(unknown.pop("updated_at")).tzinfo
    assert unknown == {**base, "state": "UNKNOWN", "attempt_no": 1}
    assert asyncio.run(execute(True)) == "SUCCEEDED"
    success = read()
    assert datetime.fromisoformat(success.pop("updated_at")).tzinfo
    marker = f"fake_publish:v1\0{aid}\0demo-a\0{digest}"
    assert success == {
        **base,
        "state": "SUCCEEDED",
        "attempt_no": 1,
        "receipt_digest": sha256(marker.encode()).hexdigest(),
    }
    assert client.get(path, **scoped(db, "b")).status_code == 404
    assert rows(db, "SELECT count(*) FROM fake_provider.effects") == [(1,)]
