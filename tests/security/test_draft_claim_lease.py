"""A keyed draft claim left by a stopped process is taken over after its lease (G-N2)."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from fastapi.testclient import TestClient
from test_conversation_gate import make_phase

from buddy.conversation.repository import DRAFT_CLAIM_LEASE_SECONDS, ConversationRepository
from buddy.conversation.service import ConversationService
from buddy.gateway.app import create_app
from buddy.model_gateway.budgets import MAX_PROVIDER_TIMEOUT_SECONDS
from buddy.model_gateway.service import GatewayError, ModelGateway

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P02-T01")]
ROUTE = "/api/v1/intent-drafts"


@pytest.fixture
def phase(upgraded):
    return make_phase(upgraded, "head")


def post(client, phase, key):
    return client.post(
        ROUTE,
        headers={**phase.auth("a"), "Idempotency-Key": key},
        json={"project_id": str(phase.a), "owner_words": "Review my demo repo."},
    )


def expire_leases(phase):
    with connect(phase.database) as admin:
        admin.execute(
            "UPDATE conversation.draft_request_keys "
            "SET lease_until = statement_timestamp() - interval '1 second' "
            "WHERE lease_until IS NOT NULL"
        )


def claim(phase):
    return phase.query(
        "SELECT draft_id, attempt_id, lease_until IS NOT NULL, failure_code "
        "FROM conversation.draft_request_keys"
    )


def test_lease_outlasts_the_model_deadline():
    # The model gateway gives up after two provider timeouts; the lease must outlast that.
    assert DRAFT_CLAIM_LEASE_SECONDS >= 4 * MAX_PROVIDER_TIMEOUT_SECONDS
    assert DRAFT_CLAIM_LEASE_SECONDS <= 600


def test_claim_of_a_stopped_process_is_pending_then_taken_over(phase, monkeypatch):
    generate = ModelGateway.generate
    calls = 0

    async def counted(self, **kwargs):
        nonlocal calls
        calls += 1
        return await generate(self, **kwargs)

    async def crashed(self, message):
        raise RuntimeError("process stopped before the draft committed")

    async def never_released(self, *args):
        return None

    key = str(uuid4())
    monkeypatch.setattr(ModelGateway, "generate", counted)
    with monkeypatch.context() as stopped:
        # A stopped process neither commits nor releases its claim.
        stopped.setattr(ConversationRepository, "create_message", crashed)
        stopped.setattr(ConversationService, "_release_claim", never_released)
        with TestClient(
            create_app(phase.settings, phase.gateway), raise_server_exceptions=False
        ) as client:
            assert post(client, phase, key).status_code == 500
    [(draft_id, first_attempt, leased, failure)] = claim(phase)
    assert leased and failure is None and first_attempt == draft_id

    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        pending = post(client, phase, key)
        assert pending.status_code == 409
        assert pending.json()["code"] == "DRAFT_REQUEST_PENDING"
        assert calls == 1
        expire_leases(phase)
        taken = post(client, phase, key)
        assert taken.status_code == 201, taken.text
        assert taken.json()["id"] == str(draft_id)
        assert calls == 2
        assert post(client, phase, key).json() == taken.json() and calls == 2
    [(same_draft, takeover, leased, failure)] = claim(phase)
    assert same_draft == draft_id and takeover != first_attempt
    assert not leased and failure is None
    # Each attempt was budgeted under its own scope.
    assert sorted(phase.query("SELECT scope_id FROM model_gateway.model_usage")) == sorted(
        [(first_attempt,), (takeover,)]
    )
    assert phase.query("SELECT count(*) FROM conversation.intent_drafts") == [(1,)]
    assert phase.query("SELECT count(*) FROM conversation.messages") == [(1,)]


@pytest.mark.parametrize("late", ["commit", "model_failure", "busy", "crash"])
def test_attempt_that_was_taken_over_cannot_commit_or_settle(phase, monkeypatch, late):
    generate = ModelGateway.generate
    entered, release = Event(), Event()
    calls = 0

    async def first_held(self, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            assert await asyncio.to_thread(release.wait, 10)
            if late == "model_failure":
                raise GatewayError("MODEL_TIMEOUT")
            if late == "busy":
                raise GatewayError("MODEL_CAPACITY_BUSY")
            if late == "crash":
                raise RuntimeError("late local failure")
        return await generate(self, **kwargs)

    monkeypatch.setattr(ModelGateway, "generate", first_held)
    key = str(uuid4())
    with TestClient(
        create_app(phase.settings, phase.gateway), raise_server_exceptions=False
    ) as client:
        with ThreadPoolExecutor(max_workers=1) as pool:
            stale = pool.submit(post, client, phase, key)
            try:
                assert entered.wait(8)
                # The first attempt outlived its lease; a retry takes the claim over.
                expire_leases(phase)
                taken = post(client, phase, key)
            finally:
                release.set()
            late_reply = stale.result(timeout=10)
        assert taken.status_code == 201, taken.text
        assert late_reply.status_code != 201
        if late == "commit":
            assert late_reply.status_code == 409
            assert late_reply.json()["code"] == "DRAFT_REQUEST_PENDING"
        replay = post(client, phase, key)
        assert replay.status_code == 201 and replay.json() == taken.json()
    [(draft_id, _, leased, failure)] = claim(phase)
    assert str(draft_id) == taken.json()["id"] and not leased and failure is None
    assert phase.query("SELECT count(*) FROM conversation.intent_drafts") == [(1,)]
    assert phase.query("SELECT count(*) FROM conversation.messages") == [(1,)]
    assert phase.query("SELECT count(*) FROM conversation.conversations") == [(1,)]


def test_settled_claims_are_never_taken_over_and_grants_stay_narrow(phase, monkeypatch):
    async def failed(self, **kwargs):
        raise GatewayError("MODEL_BUDGET_DENIED")

    key = str(uuid4())
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        created = post(client, phase, key)
        assert created.status_code == 201
        with monkeypatch.context() as denied:
            denied.setattr(ModelGateway, "generate", failed)
            other = str(uuid4())
            assert post(client, phase, other).json()["code"] == "MODEL_BUDGET_DENIED"
            expire_leases(phase)
            assert post(client, phase, key).json() == created.json()
            assert post(client, phase, other).json()["code"] == "MODEL_BUDGET_DENIED"
    assert phase.query("SELECT count(*) FROM model_gateway.model_usage") == [(1,)]
    assert phase.query(
        "SELECT count(*) FROM conversation.draft_request_keys WHERE lease_until IS NOT NULL"
    ) == [(0,)]
    assert phase.query("""
        SELECT has_table_privilege('buddy_gateway', 'conversation.draft_request_keys', 'DELETE'),
               has_column_privilege('buddy_gateway', 'conversation.draft_request_keys',
                   'draft_id', 'UPDATE'),
               has_column_privilege('buddy_gateway', 'conversation.draft_request_keys',
                   'lease_until', 'UPDATE'),
               has_function_privilege('buddy_gateway',
                   'conversation.release_draft_attempt(uuid,uuid,uuid,uuid)', 'EXECUTE'),
               has_function_privilege('buddy_workflow_worker',
                   'conversation.release_draft_attempt(uuid,uuid,uuid,uuid)', 'EXECUTE')
    """) == [(False, False, True, True, False)]


def test_draft_committed_by_a_pre_lease_binary_is_replayed_not_taken_over(phase, monkeypatch):
    # A binary from before 0033 commits a draft without clearing the lease that the upgrade
    # gave its in-flight claim. After that lease ends, a retry must replay the draft, not
    # call the model again and collide with the committed draft ID.
    generate = ModelGateway.generate
    calls = 0

    async def counted(self, **kwargs):
        nonlocal calls
        calls += 1
        return await generate(self, **kwargs)

    monkeypatch.setattr(ModelGateway, "generate", counted)
    key = str(uuid4())
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        created = post(client, phase, key)
        assert created.status_code == 201 and calls == 1
        with connect(phase.database) as admin:
            admin.execute(
                "UPDATE conversation.draft_request_keys "
                "SET lease_until = statement_timestamp() - interval '1 second'"
            )
        replay = post(client, phase, key)
        assert replay.status_code == 201, replay.text
        assert replay.json() == created.json() and calls == 1
    [(draft_id, attempt, leased, failure)] = claim(phase)
    assert attempt == draft_id and leased and failure is None
    assert phase.query("SELECT count(*) FROM conversation.intent_drafts") == [(1,)]


def test_upgrade_leases_only_claims_left_unsettled(upgraded):
    phase = make_phase(upgraded, "0032_claim_row_security")
    with connect(phase.database) as admin:
        actor = admin.execute(
            "SELECT actor_id FROM identity.memberships WHERE project_id=%s LIMIT 1", (phase.a,)
        ).fetchone()[0]
        stuck, failed = uuid4(), uuid4()
        admin.execute(
            """INSERT INTO conversation.draft_request_keys
                   (project_id, actor_id, key_digest, request_digest, draft_id,
                    failure_code, created_at)
               VALUES (%s,%s,repeat('a',64),repeat('b',64),%s,NULL,now() - interval '1 hour'),
                      (%s,%s,repeat('c',64),repeat('d',64),%s,'MODEL_TIMEOUT',now())""",
            (phase.a, actor, stuck, phase.a, actor, failed),
        )
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    rows = dict(
        (draft, (attempt, expired))
        for draft, attempt, expired in phase.query(
            "SELECT draft_id, attempt_id, lease_until <= now() FROM conversation.draft_request_keys"
        )
    )
    assert rows == {stuck: (stuck, True), failed: (None, None)}
