"""An expired, undecided suggestion can be replaced once; decided ones never are."""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from conftest import connect
from fastapi.testclient import TestClient
from test_access import message
from test_conversation_gate import decision, make_phase, response_ok, suggestion

from buddy.gateway.app import create_app
from buddy.model_gateway.service import GatewayError, ModelGateway

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P02-T07")]


@pytest.fixture
def phase(upgraded):
    return make_phase(upgraded, "head")


@pytest.fixture
def client(phase):
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        yield client


def expire(phase, identifier):
    with connect(phase.database) as admin:
        admin.execute(
            "UPDATE inbox.inbox_suggestions SET expires_at=now()-interval '1 second' WHERE id=%s",
            (identifier,),
        )


def renew(client, phase, inbox_id, version, owner="a"):
    return client.post(
        f"/api/v1/inbox/{inbox_id}/suggestions",
        params={"project_id": str(phase.a)},
        headers=phase.auth(owner),
        json={"expected_version": version},
    )


def listed(client, phase, inbox_id):
    return client.get(
        f"/api/v1/inbox/{inbox_id}/suggestions",
        params={"project_id": str(phase.a)},
        headers=phase.auth("a"),
    ).json()["items"]


def item(client, phase, inbox_id):
    page = client.get(
        "/api/v1/inbox", params={"project_id": str(phase.a)}, headers=phase.auth("a")
    ).json()
    return next(row for row in page["items"] if row["id"] == inbox_id)


def test_renewal_uses_the_current_item_version_and_keeps_history(client, phase):
    first = suggestion(client, phase)
    inbox_id = first["inbox_id"]
    assert renew(client, phase, inbox_id, 2).status_code == 409  # Still open for a decision.
    expire(phase, first["id"])
    assert listed(client, phase, inbox_id) == []
    current = item(client, phase, inbox_id)
    assert (current["status"], current["version"]) == ("SUMMARIZED", 2)
    assert renew(client, phase, inbox_id, 1).status_code == 409
    assert renew(client, phase, inbox_id, 2, owner="b").status_code == 404

    second = response_ok(renew(client, phase, inbox_id, current["version"]))
    assert second["id"] != first["id"] and second["source_version"] == 2
    assert second["source_ref"] == first["source_ref"]
    assert listed(client, phase, inbox_id) == [second]
    assert item(client, phase, inbox_id)["version"] == 3
    for version in (2, 3):
        assert renew(client, phase, inbox_id, version).status_code == 409
    assert phase.query(
        "SELECT status, version, decided_by, source_digest IS NOT NULL "
        "FROM inbox.inbox_suggestions WHERE id=%s",
        (first["id"],),
    ) == [("EXPIRED", 2, None, True)]
    for version in (1, 2):
        for action in ("accept", "dismiss"):
            refused = decision(
                client, phase, first["id"], str(uuid4()), action=action, version=version
            )
            assert refused.status_code == 409
    accepted = decision(client, phase, second["id"], "renewed")
    assert accepted.status_code == 200
    assert decision(client, phase, second["id"], "renewed").json() == accepted.json()


@pytest.mark.parametrize("action", ("accept", "dismiss"))
def test_decided_suggestion_is_never_renewed(client, phase, action):
    first = suggestion(client, phase)
    assert decision(client, phase, first["id"], "once", action=action).status_code == 200
    expire(phase, first["id"])
    assert renew(client, phase, first["inbox_id"], 2).status_code == 409
    assert phase.query("SELECT count(*) FROM inbox.inbox_suggestions") == [(1,)]


def test_expired_suggestion_is_refused_and_concurrent_renewals_create_one(client, phase):
    first = suggestion(client, phase)
    expire(phase, first["id"])
    assert decision(client, phase, first["id"], "late").status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _: renew(client, phase, first["inbox_id"], 2), range(2)))
    assert sorted(code.status_code for code in codes) == [201, 409]
    assert phase.query(
        "SELECT status, count(*) FROM inbox.inbox_suggestions GROUP BY 1 ORDER BY 1"
    ) == [("EXPIRED", 1), ("SUGGESTED", 1)]


def test_schema_allows_one_live_suggestion_and_no_decided_history(client, phase):
    first = suggestion(client, phase)
    columns = "inbox_id,project_id,source_ref,source_digest,intent"
    with connect(phase.database, autocommit=True) as admin:
        with pytest.raises(psycopg.errors.UniqueViolation):
            admin.execute(
                f"INSERT INTO inbox.inbox_suggestions(id,source_version,status,version,{columns}) "
                f"SELECT gen_random_uuid(),9,'SUGGESTED',1,{columns} FROM inbox.inbox_suggestions"
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            admin.execute(
                "UPDATE inbox.inbox_suggestions SET status='EXPIRED',decision_key='k' WHERE id=%s",
                (first["id"],),
            )


def test_long_multibyte_message_is_accepted_but_not_summarized(client, phase):
    text = "\u0c95" * 6000  # 18,000 UTF-8 bytes in 6,000 characters.
    body = json.dumps({**json.loads(message(event="long")), "content": text}).encode()
    received = phase.call_hook(client, body)
    assert received.status_code == 202
    response = renew(client, phase, received.json()["inbox_id"], 1)
    assert response.status_code == 422
    assert response.json()["code"] == "MODEL_INPUT_LIMIT"
    assert response.json()["retryable"] is False
    assert item(client, phase, received.json()["inbox_id"])["status"] == "NEW"
    assert phase.query("SELECT count(*) FROM model_gateway.model_usage") == [(0,)]


def test_busy_summary_is_retryable_and_changes_nothing(client, phase, monkeypatch):
    async def busy(*args, **kwargs):
        raise GatewayError("MODEL_CAPACITY_BUSY")

    inbox_id = phase.call_hook(client, message(event="busy")).json()["inbox_id"]
    with monkeypatch.context() as patch:
        patch.setattr(ModelGateway, "generate", busy)
        response = renew(client, phase, inbox_id, 1)
        assert response.status_code == 503 and response.json()["retryable"] is True
    assert renew(client, phase, inbox_id, 1).status_code == 201


def test_only_transient_model_outcomes_are_retryable(client, phase, monkeypatch):
    code = ""

    async def failed(*args, **kwargs):
        raise GatewayError(code)

    inbox_id = phase.call_hook(client, message(event="transient")).json()["inbox_id"]
    with monkeypatch.context() as patch:
        patch.setattr(ModelGateway, "generate", failed)
        for code, retryable in (
            ("MODEL_TIMEOUT", True),
            ("MODEL_RATE_LIMITED", True),
            ("MODEL_PROVIDER_ERROR", True),
            ("MODEL_OUTPUT_INVALID", False),
            ("MODEL_BUDGET_DENIED", False),
        ):
            response = renew(client, phase, inbox_id, 1)
            assert response.status_code == 503 and response.json()["code"] == code
            assert response.json()["retryable"] is retryable, code
    assert renew(client, phase, inbox_id, 1).status_code == 201
