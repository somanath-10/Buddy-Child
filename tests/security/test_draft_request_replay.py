"""Current-schema draft retry guarantees; PostgreSQL and fake models only."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT
from fastapi.testclient import TestClient
from test_conversation_gate import make_phase

from buddy.conversation.repository import ConversationRepository
from buddy.conversation.service import ConversationService
from buddy.gateway.app import create_app
from buddy.model_gateway.service import GatewayError, ModelGateway

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P02-T01")]
ROUTE = "/api/v1/intent-drafts"


@pytest.fixture
def phase(upgraded):
    # Exercise the upgrade that added the keys, not a rebuilt schema hardcoded into a test,
    # then the later claim changes the current gateway code relies on (0024 release, 0033
    # lease).
    prior = make_phase(upgraded, "0018_notifier_receipt_priority")
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0019_draft_request_keys")
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    return prior


def owner_post(
    client, phase, key, *, who="a", project=None, cid=None, words="Review my demo repo."
):
    project = str(project or phase.a)
    headers = {**phase.auth(who), "Idempotency-Key": key}
    if cid is None:
        return client.post(
            ROUTE, headers=headers, json={"project_id": project, "owner_words": words}
        )
    return client.post(
        f"/api/v1/conversations/{cid}/messages",
        headers=headers,
        params={"project_id": project},
        json={"owner_words": words},
    )


def check_error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["code"] == code


def test_concurrent_claim_loss_of_response_edit_and_scope(phase, monkeypatch):
    key = str(uuid4())
    entered, release = Event(), Event()
    generate = ModelGateway.generate

    async def held(self, **kwargs):
        entered.set()
        assert await asyncio.to_thread(release.wait, 10)
        return await generate(self, **kwargs)

    monkeypatch.setattr(ModelGateway, "generate", held)
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(owner_post, client, phase, key)
            try:
                assert entered.wait(8)
                check_error(owner_post(client, phase, key), 409, "DRAFT_REQUEST_PENDING")
                check_error(
                    owner_post(client, phase, key, words="Another request"),
                    409,
                    "IDEMPOTENCY_CONFLICT",
                )
                check_error(owner_post(client, phase, key, who="b"), 404, "NOT_FOUND")
            finally:
                release.set()
            first = pending.result(timeout=8)
        assert first.status_code == 201
        draft = first.json()

    # A new app/connection simulates a lost success response and process restart.
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        replay = owner_post(client, phase, key)
        assert replay.status_code == 201 and replay.json() == draft
        assert phase.query("SELECT count(*) FROM conversation.messages") == [(1,)]
        assert phase.query("SELECT count(*) FROM conversation.conversations") == [(1,)]
        assert phase.query("SELECT count(*) FROM conversation.intent_drafts") == [(1,)]
        assert phase.query(
            "SELECT count(*) FROM model_gateway.model_usage WHERE scope_id=%s", (draft["id"],)
        ) == [(1,)]
        assert phase.query(
            "SELECT count(*) FROM audit.audit_events WHERE event='intent_draft_created'"
        ) == [(1,)]
        assert phase.query("SELECT count(*) FROM goals.goals") == [(0,)]
        edited = client.patch(
            f"{ROUTE}/{draft['id']}",
            headers=phase.auth("a"),
            params={"project_id": str(phase.a)},
            json={"intent": "clarify", "expected_version": 1},
        )
        assert edited.status_code == 200
        assert owner_post(client, phase, key).json() == edited.json()
        other = owner_post(client, phase, key, who="b", project=phase.b)
        assert other.status_code == 201 and other.json()["id"] != draft["id"]
        assert phase.query("SELECT count(*) FROM conversation.draft_request_keys") == [(2,)]
        assert phase.query("SELECT count(*) FROM model_gateway.model_usage") == [(2,)]


def test_conversation_binding_key_validation_and_immutable_scope(phase):
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        cid = client.post(
            "/api/v1/conversations", headers=phase.auth("a"), json={"project_id": str(phase.a)}
        ).json()["id"]
        data = {"project_id": str(phase.a), "owner_words": "Review my demo repo."}
        for keys in (["bad key"], [""], ["a" * 129], ["one", "two"]):
            bad = client.post(
                ROUTE,
                headers=[*phase.auth("a").items(), *(("Idempotency-Key", k) for k in keys)],
                json=data,
            )
            check_error(bad, 422, "INVALID_IDEMPOTENCY_KEY")
        assert phase.query("SELECT count(*) FROM conversation.draft_request_keys") == [(0,)]
        key = str(uuid4())
        first = owner_post(client, phase, key, cid=cid)
        assert (
            first.status_code == 201
            and owner_post(client, phase, key, cid=cid).json() == first.json()
        )
        check_error(owner_post(client, phase, key), 409, "IDEMPOTENCY_CONFLICT")
        check_error(owner_post(client, phase, key, cid=uuid4()), 404, "NOT_FOUND")
        assert phase.query("SELECT count(*) FROM model_gateway.model_usage") == [(1,)]
        assert phase.query("""
            SELECT has_table_privilege('buddy_gateway', 'conversation.draft_request_keys', 'DELETE'),
                   has_column_privilege('buddy_gateway', 'conversation.draft_request_keys', 'request_digest', 'UPDATE'),
                   has_column_privilege('buddy_gateway', 'conversation.draft_request_keys', 'draft_id', 'UPDATE'),
                   has_table_privilege('buddy_workflow_worker', 'conversation.draft_request_keys','SELECT')
        """) == [(False, False, False, False)]


def test_unknown_post_model_interruption_and_terminal_failure_do_not_redispatch(phase, monkeypatch):
    key = str(uuid4())

    async def interrupted(*args, **kwargs):
        raise RuntimeError("synthetic crash before commit")

    async def stopped(*args, **kwargs):
        return None

    with monkeypatch.context() as mp:
        # A process that stops after the model call neither commits nor releases its claim.
        mp.setattr(ConversationRepository, "create_message", interrupted)
        mp.setattr(ConversationService, "_release_claim", stopped)
        with TestClient(
            create_app(phase.settings, phase.gateway), raise_server_exceptions=False
        ) as client:
            assert owner_post(client, phase, key).status_code == 500

    calls = 0

    async def rejected(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise GatewayError("MODEL_BUDGET_DENIED")

    monkeypatch.setattr(ModelGateway, "generate", rejected)
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        check_error(owner_post(client, phase, key), 409, "DRAFT_REQUEST_PENDING")
        assert calls == 0
        other_key = str(uuid4())
        for _ in range(2):
            check_error(owner_post(client, phase, other_key), 503, "MODEL_BUDGET_DENIED")
        assert calls == 1
    assert phase.query("SELECT count(*) FROM conversation.messages") == [(0,)]
    assert phase.query("SELECT count(*) FROM conversation.intent_drafts") == [(0,)]
    assert phase.query("SELECT count(*) FROM model_gateway.model_usage") == [(1,)]
