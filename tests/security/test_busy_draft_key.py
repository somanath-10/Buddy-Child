"""A busy model gateway or a non-model failure must not turn an idempotency key into a dead key."""

import asyncio
from uuid import uuid4

import pytest
from conftest import connect
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from test_conversation_gate import make_phase

from buddy.conversation.repository import ConversationRepository
from buddy.gateway.app import create_app
from buddy.model_gateway.service import GatewayError, ModelGateway

pytestmark = pytest.mark.gate("P02-T01")


@pytest.fixture
def phase(upgraded):
    return make_phase(upgraded, "head")


@pytest.mark.integration
@pytest.mark.security
def test_busy_draft_request_releases_its_key(phase, monkeypatch):
    generate = ModelGateway.generate
    calls = 0

    async def busy_once(self, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise GatewayError("MODEL_CAPACITY_BUSY")
        return await generate(self, **kwargs)

    monkeypatch.setattr(ModelGateway, "generate", busy_once)
    with TestClient(create_app(phase.settings, phase.gateway)) as client:

        def post(words="Review my demo repo."):
            return client.post(
                "/api/v1/intent-drafts",
                headers={**phase.auth("a"), "Idempotency-Key": "same-key"},
                json={"project_id": str(phase.a), "owner_words": words},
            )

        busy = post()
        assert busy.status_code == 503
        assert busy.json()["code"] == "MODEL_CAPACITY_BUSY" and busy.json()["retryable"] is True
        assert phase.query("SELECT count(*) FROM conversation.draft_request_keys") == [(0,)]
        created = post()
        assert created.status_code == 201
        assert post().json() == created.json() and calls == 2
        assert post("Different words").status_code == 409

        edit = client.patch(
            f"/api/v1/intent-drafts/{created.json()['id']}",
            headers=phase.auth("a"),
            params={"project_id": str(phase.a)},
            json={"expected_version": 1, "intent": "explain", "criteria": ["a\x00b"]},
        )
        assert edit.status_code == 422 and edit.json()["code"] == "INVALID_REQUEST"

    # The narrow function cannot remove a claim that produced a draft or a terminal failure.
    with connect(phase.database) as admin:
        actor, claimed = admin.execute(
            "SELECT actor_id, draft_id FROM conversation.draft_request_keys"
        ).fetchone()
        failed = uuid4()
        admin.execute(
            """INSERT INTO conversation.draft_request_keys
               VALUES (%s,%s,repeat('a',64),repeat('b',64),%s,'MODEL_TIMEOUT')""",
            (phase.a, actor, failed),
        )
    with connect(phase.gateway) as gateway:
        for draft in (claimed, failed):
            gateway.execute(
                "SELECT conversation.release_draft_claim(%s,%s,%s)", (phase.a, actor, draft)
            )
    assert phase.query("SELECT count(*) FROM conversation.draft_request_keys") == [(2,)]
    assert phase.query("""
        SELECT has_table_privilege('buddy_gateway','conversation.draft_request_keys','DELETE'),
               has_function_privilege('buddy_workflow_worker',
                   'conversation.release_draft_claim(uuid,uuid,uuid)','EXECUTE')
    """) == [(False, False)]


@pytest.mark.integration
@pytest.mark.security
def test_failure_after_the_claim_that_is_not_a_model_outcome_releases_its_key(phase, monkeypatch):
    # A database failure, a bug or a cancellation is not the key's result. Before, the claim
    # stayed pending for ever and every retry with the same key returned 409.
    generate = ModelGateway.generate
    calls = 0

    async def counted(self, **kwargs):
        nonlocal calls
        calls += 1
        return await generate(self, **kwargs)

    create_message = ConversationRepository.create_message
    failures = [
        OperationalError("INSERT", {}, Exception("connection lost")),
        RuntimeError("synthetic bug"),
        asyncio.CancelledError(),
    ]

    async def flaky(self, message):
        if failures:
            raise failures.pop(0)
        return await create_message(self, message)

    monkeypatch.setattr(ModelGateway, "generate", counted)
    monkeypatch.setattr(ConversationRepository, "create_message", flaky)
    with TestClient(
        create_app(phase.settings, phase.gateway), raise_server_exceptions=False
    ) as client:

        def post():
            return client.post(
                "/api/v1/intent-drafts",
                headers={**phase.auth("a"), "Idempotency-Key": "same-key"},
                json={"project_id": str(phase.a), "owner_words": "Review my demo repo."},
            )

        lost = post()
        assert lost.status_code == 503 and lost.json()["code"] == "DEPENDENCY_UNAVAILABLE"
        assert lost.json()["retryable"] is True
        assert phase.query("SELECT count(*) FROM conversation.draft_request_keys") == [(0,)]
        assert post().status_code == 500
        assert phase.query("SELECT count(*) FROM conversation.draft_request_keys") == [(0,)]
        assert post().status_code == 500
        assert phase.query("SELECT count(*) FROM conversation.draft_request_keys") == [(0,)]
        created = post()
        assert created.status_code == 201
        assert post().json() == created.json() and calls == 4
    assert phase.query("SELECT count(*) FROM conversation.intent_drafts") == [(1,)]


@pytest.mark.integration
@pytest.mark.security
def test_transient_model_outcome_is_retryable_only_without_a_key(phase, monkeypatch):
    async def rate_limited(self, **kwargs):
        raise GatewayError("MODEL_RATE_LIMITED")

    monkeypatch.setattr(ModelGateway, "generate", rate_limited)
    with TestClient(create_app(phase.settings, phase.gateway)) as client:

        def post(**headers):
            return client.post(
                "/api/v1/intent-drafts",
                headers={**phase.auth("a"), **headers},
                json={"project_id": str(phase.a), "owner_words": "Review my demo repo."},
            )

        keyless = post()
        assert keyless.status_code == 503 and keyless.json()["retryable"] is True
        # The key keeps this dispatched outcome and replays it, so the same request cannot pass.
        for _ in range(2):
            keyed = post(**{"Idempotency-Key": "kept"})
            assert keyed.json()["code"] == "MODEL_RATE_LIMITED"
            assert keyed.json()["retryable"] is False
