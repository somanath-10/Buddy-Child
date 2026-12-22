"""A busy model gateway must not turn an owner's idempotency key into a dead key."""

from uuid import uuid4

import pytest
from conftest import connect
from fastapi.testclient import TestClient
from test_conversation_gate import make_phase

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
