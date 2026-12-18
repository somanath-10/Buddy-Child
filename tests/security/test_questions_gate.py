"""Question gate on the real gateway and worker DB roles, with no worker running."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID, uuid4

import pytest
from conftest import ROOT, connect, workflow_auth
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.exceptions import ApplicationError

from buddy.gateway.app import create_app
from buddy.goals.workflow import locked_goal
from buddy.owner_decisions import repository
from buddy.owner_decisions.repository import create_question, refresh_question
from buddy.workflows.activities import GoalActivities

pytestmark = [pytest.mark.security, pytest.mark.integration, pytest.mark.gate("P04-T08")]


@pytest.fixture
def db(workflow_database, workflow_goal):
    # Publish the local validated plan under the worker role. No Temporal,
    # actuator or background task competes with the deterministic CAS tests.
    database = workflow_database

    async def plan():
        engine = create_async_engine(database.worker.url())
        try:
            await GoalActivities(engine).load_plan(str(workflow_goal))
        finally:
            await engine.dispose()

    asyncio.run(plan())
    return database


@pytest.fixture
def client(db):
    with TestClient(create_app(db.settings, db.gateway)) as client:
        yield client


def worker(db, goal, operation=create_question, **kwargs):
    async def run():
        engine = create_async_engine(db.worker.url())
        try:
            async with locked_goal(engine, str(goal)) as state:
                question = await operation(
                    state.conn, project_id=db.project_a, goal_id=goal, plan_revision=1, **kwargs
                )
                if question.state == "OPEN" and state.goal.status == "RUNNING":
                    await state.move("WAITING_OWNER")
                return question
        finally:
            await engine.dispose()

    return asyncio.run(run())


def rows(db, query, *args):
    with connect(db.admin) as conn:
        return conn.execute(query, args).fetchall()


def scoped(db, owner="a", project=None):
    return {
        "headers": workflow_auth(db, owner),
        "params": {"project_id": str(project or db.project_a)},
    }


def send(client, db, q, *, key="answer-1", owner="a", project=None, **changes):
    options = scoped(db, owner, project)
    options["headers"]["Idempotency-Key"] = key
    data = {
        "decision_digest": q.decision_digest,
        "expected_version": q.version,
        "response_kind": "choice",
        "choice_id": "continue",
        **changes,
    }
    return client.post(f"/api/v1/questions/{q.id}/answer", json=data, **options)


def counts(db):
    return rows(
        db,
        """
        SELECT (SELECT count(*) FROM owner_decisions.questions),
               (SELECT count(*) FROM notifier.outbox),
               (SELECT count(*) FROM owner_decisions.answers),
               (SELECT count(*) FROM workflow_bridge.deliveries WHERE signal_kind='answer')
    """,
    )[0]


def test_question_bound_to_scope_exact_idempotency_and_no_actions(client, db, workflow_goal):
    q = worker(db, workflow_goal)
    assert worker(db, workflow_goal, ttl_seconds=5) == q
    assert counts(db) == (1, 1, 0, 0)
    assert rows(db, "SELECT priority,template,question_id FROM notifier.outbox") == [
        ("P0", "owner_question", q.id)
    ]
    path = f"/api/v1/questions/{q.id}"
    goal_path = f"/api/v1/goals/{workflow_goal}/questions"
    before = client.get(path, **scoped(db)).json()
    contract = json.loads((ROOT / "contracts/owner-question.schema.json").read_text())
    Draft202012Validator(contract, format_checker=FormatChecker()).validate(before)
    assert before["question_id"] == str(q.id)
    assert client.get(goal_path, **scoped(db)).json() == {"items": [before]}
    assert client.get(path, params={"project_id": str(db.project_a)}).status_code == 401
    for owner, project in (("b", db.project_a), ("b", db.project_b), ("a", db.project_b)):
        assert client.get(path, **scoped(db, owner, project)).status_code == 404
        assert client.get(goal_path, **scoped(db, owner, project)).status_code == 404
        assert send(client, db, q, owner=owner, project=project).status_code == 404
    for changes in (
        {"expected_version": 2},
        {"choice_id": "deploy"},
        {"decision_digest": "0" * 64},
        {"response_kind": "answer", "choice_id": None, "answer_ref": "foreign"},
    ):
        assert send(client, db, q, **changes).status_code == 409
    for changes in (
        {"answer_ref": "untrusted"},
        {"choice_id": None},
        {"choice_id": "../broader"},
        {"expected_version": True},
        {"actor_id": str(uuid4())},
        {"approval": True},
        {"key": "bad key"},
    ):
        assert send(client, db, q, **changes).status_code == 422
    assert counts(db) == (1, 1, 0, 0)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: send(client, db, q), range(2)))
    assert [r.status_code for r in responses] == [202, 202]
    receipt = responses[0].json()
    assert receipt == responses[1].json()
    assert receipt["state"] == "ANSWERED"
    assert send(client, db, q, key="different").status_code == 409
    assert send(client, db, q, choice_id="review_only").status_code == 409
    assert send(client, db, q, expected_version=2).status_code == 409
    assert counts(db) == (1, 1, 1, 1)
    assert rows(
        db, "SELECT subject_ref FROM workflow_bridge.command_outbox WHERE kind='workflow.signal'"
    ) == [(UUID(receipt["answer_id"]),)]
    after = client.get(path, **scoped(db)).json()
    assert after == {**before, "state": "ANSWERED", "version": 2}
    assert worker(db, workflow_goal, refresh_question).state == "ANSWERED"
    assert rows(db, "SELECT status,constraints FROM goals.goals") == [
        ("WAITING_OWNER", {"deploy": False})
    ]
    assert rows(
        db, "SELECT event FROM audit.audit_events WHERE target_id=%s ORDER BY event", q.id
    ) == [("question_answered",), ("question_created",)]
    assert not rows(
        db,
        "SELECT tablename FROM pg_tables WHERE tablename IN ('action_proposals','action_ledger','approvals','tool_calls')",
    )


def test_creation_and_answer_rollback_if_outbox_write_fails(client, db, workflow_goal, monkeypatch):
    async def after_notification(*args, **kwargs):
        await enqueue(*args, **kwargs)
        raise RuntimeError("simulated notification fault")

    async def after_signal(*args, **kwargs):
        await append(*args, **kwargs)
        raise RuntimeError("simulated signal fault")

    enqueue, append = repository.enqueue_question, repository.append_signal
    with monkeypatch.context() as m:
        m.setattr(repository, "enqueue_question", after_notification)
        with pytest.raises(RuntimeError, match="notification fault"):
            worker(db, workflow_goal)
    assert counts(db) == (0, 0, 0, 0)
    q = worker(db, workflow_goal)
    with monkeypatch.context() as m:
        m.setattr(repository, "append_signal", after_signal)
        assert send(client, db, q).status_code == 500
    assert counts(db) == (1, 1, 0, 0)
    assert worker(db, workflow_goal, refresh_question) == q
    assert send(client, db, q).status_code == 202
    assert counts(db) == (1, 1, 1, 1)


def test_expiry_and_answer_cas_at_server_deadline(client, db, workflow_goal, monkeypatch):
    q = worker(db, workflow_goal, ttl_seconds=1)
    # Force an answer transaction to begin *before* expiry and cross the
    # deadline with the question row locked. The worker timer races the same CAS.
    close = repository._close
    locked = Event()

    async def cross_deadline(conn, question, desired):
        if desired == "ANSWERED":
            assert await conn.scalar(
                text("SELECT transaction_timestamp() < :deadline"),
                {"deadline": question.expires_at},
            )
            locked.set()
            while await conn.scalar(
                text("SELECT clock_timestamp() < :deadline"), {"deadline": question.expires_at}
            ):
                await asyncio.sleep(0.05)
        return await close(conn, question, desired)

    monkeypatch.setattr(repository, "_close", cross_deadline)
    with ThreadPoolExecutor(max_workers=2) as pool:
        answer = pool.submit(send, client, db, q)
        assert locked.wait(4)
        timer = pool.submit(worker, db, workflow_goal, refresh_question)
        assert answer.result().status_code == 410
        assert timer.result().state == "EXPIRED"
    assert counts(db) == (1, 1, 0, 0)
    assert rows(db, "SELECT state,version FROM owner_decisions.questions") == [("EXPIRED", 2)]
    assert rows(db, "SELECT count(*) FROM audit.audit_events WHERE event='question_expired'") == [
        (1,)
    ]
    assert send(client, db, q).status_code == 410


def test_reference_only_clarification_evidence_and_decline(client, db, workflow_goal):
    for invalid in (
        {"ttl_seconds": 86401},
        {"ttl_seconds": 0},
        {"question_text_ref": "raw-text"},
        {"choice_ids": ("deploy",)},
        {"task_id": "missing"},
    ):
        # The Activity boundary redacts decision conflicts into a permanent failure.
        with pytest.raises(ApplicationError, match="INVALID_STATE") as rejected:
            worker(db, workflow_goal, **invalid)
        assert rejected.value.type == "INVALID" and rejected.value.non_retryable
    assert counts(db) == (0, 0, 0, 0)
    q = worker(
        db,
        workflow_goal,
        kind="clarification",
        question_text_ref="clarify_fixture_scope",
        choice_ids=(),
    )
    assert send(client, db, q).status_code == 409
    fact = {"response_kind": "answer", "choice_id": None}
    assert send(client, db, q, **fact, answer_ref=f"draft:{uuid4()}").status_code == 409
    draft = rows(db, "SELECT draft_id FROM goals.goals")[0][0]
    assert send(client, db, q, **fact, answer_ref=f"draft:{draft}").status_code == 202
    assert worker(db, workflow_goal, refresh_question).state == "ANSWERED"
    review = worker(
        db,
        workflow_goal,
        kind="evidence_review",
        question_text_ref="review_fixture_evidence",
        choice_ids=("consistent", "needs_review"),
    )
    assert (
        send(client, db, review, choice_id="consistent").status_code == 409
    )  # reused key, new target
    assert send(client, db, review, choice_id="consistent", key="review").status_code == 202
    final = worker(db, workflow_goal)
    resp = send(client, db, final, key="decline", response_kind="decline", choice_id=None)
    assert resp.status_code == 202 and resp.json()["state"] == "DECLINED"
    assert worker(db, workflow_goal, refresh_question).state == "DECLINED"
    assert counts(db) == (3, 3, 3, 3)


def test_cancelled_or_superseded_question_cannot_be_answered(client, db, workflow_goal):
    q = worker(db, workflow_goal)
    with connect(db.worker) as conn:
        conn.execute(
            "UPDATE plans.plan_revisions SET status='SUPERSEDED' WHERE goal_id=%s", (workflow_goal,)
        )
    assert send(client, db, q).status_code == 409
    assert worker(db, workflow_goal, refresh_question, cancel=True).state == "CANCELLED"
    assert send(client, db, q).status_code == 409
    assert counts(db) == (1, 1, 0, 0)


def test_pending_cancel_and_revoked_owner_block_new_answers(client, db, workflow_goal):
    q = worker(db, workflow_goal)
    version = rows(db, "SELECT version FROM goals.goals")[0][0]
    cancelled = client.post(
        f"/api/v1/goals/{workflow_goal}/cancel", json={"expected_version": version}, **scoped(db)
    )
    assert cancelled.status_code == 202
    # Worker has not handled the cancel signal yet. No answer may slip through.
    assert rows(db, "SELECT state FROM owner_decisions.questions") == [("OPEN",)]
    assert send(client, db, q).status_code == 409
    with connect(db.admin) as conn:
        conn.execute(
            "UPDATE identity.memberships SET active=false WHERE project_id=%s", (db.project_a,)
        )
    assert client.get(f"/api/v1/questions/{q.id}", **scoped(db)).status_code == 404
    assert send(client, db, q).status_code == 404
    assert counts(db) == (1, 1, 0, 0)
