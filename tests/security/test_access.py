import asyncio
import json
import secrets
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx2
import jwt
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, run
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from psycopg import sql
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.gateway.limits import RateLimit
from buddy.gateway.settings import Settings
from buddy.identity.fixtures import seed_fixture_owners
from buddy.identity.tokens import FIXTURE_AUDIENCE, FIXTURE_ISSUER, issue_fixture_token
from buddy.inbox.admission import AdmissionService
from buddy.inbox.contracts import MAX_BODY_BYTES, InboundEnvelope
from integrations.ingress.email import EmailIngress
from integrations.ingress.messaging import MessagingIngress
from integrations.ingress.signing import IngressRejected, fixture_signature

pytestmark = [pytest.mark.integration, pytest.mark.security]
P01_REVISION = "0002_access_inbox"


@dataclass
class LocalPhase:
    database: object
    gateway: object
    settings: Settings
    a: UUID
    b: UUID

    def query(self, query, args=None):
        with connect(self.database) as db:
            return db.execute(query, args).fetchall()

    def token(self, subject):
        return issue_fixture_token(
            self.settings.fixture_auth_key.get_secret_value(), f"owner-{subject}"
        )

    def auth(self, subject):
        return {"Authorization": f"Bearer {self.token(subject)}"}

    def call_hook(self, client, body, source="account-a", **overrides):
        return client.post(
            "/api/v1/webhooks/fake-webhook",
            content=body,
            headers=delivery_headers(self, "fake-webhook", body, source, **overrides),
        )


@pytest.fixture
def phase(upgraded):
    config = Config(str(ROOT / "alembic.ini"))
    command.upgrade(config, P01_REVISION)
    password = secrets.token_hex(32)
    with connect(upgraded) as admin:
        seed_fixture_owners(admin)
        projects = dict(admin.execute("SELECT scope_key, id FROM identity.projects").fetchall())
        admin.execute(sql.SQL("ALTER ROLE buddy_gateway PASSWORD {}").format(sql.Literal(password)))
    gateway = upgraded.model_copy(update={"user": "buddy_gateway", "password": SecretStr(password)})
    settings = Settings(
        env="test",
        dev_fixtures=True,
        fixture_auth_key=SecretStr(secrets.token_hex(32)),
        fixture_ingress_key=SecretStr(secrets.token_hex(32)),
    )
    return LocalPhase(upgraded, gateway, settings, projects["demo-a"], projects["demo-b"])


@pytest.fixture
def client(phase):
    with TestClient(create_app(phase.settings, phase.gateway, fixture_surface="p01")) as client:
        yield client


def message(
    channel="webhook", source="account-a", event="sample-1", text="Synthetic input", **extra
):
    event_types = {
        "webhook": "webhook.message",
        "email": "email.received",
        "messaging": "messaging.received",
    }
    return json.dumps(
        {
            "event_type": event_types[channel],
            "source_account_id": source,
            "external_event_id": event,
            "content": text,
            **extra,
        }
    ).encode()


def delivery_headers(phase, provider, body, source, *, timestamp=None, signature=None):
    timestamp = timestamp or str(int(time.time()))
    return {
        "Content-Type": "application/json",
        "X-Buddy-Source": source,
        "X-Buddy-Timestamp": timestamp,
        "X-Buddy-Signature": signature
        or fixture_signature(
            phase.settings.fixture_ingress_key.get_secret_value(), provider, source, timestamp, body
        ),
    }


def review(client, phase, inbox_id, project, actor="a", version=1, decision="review", **extra):
    return client.post(
        f"/api/v1/inbox/{inbox_id}/review",
        params={"project_id": str(project)},
        headers=phase.auth(actor),
        json={"expected_version": version, "decision": decision, **extra},
    )


def assert_only_inbox(phase, count):
    # Historical P01 schema invariant; current-stack regressions check for no work instead.
    assert phase.query("SELECT count(*) FROM inbox.inbound_events") == [(count,)]
    assert phase.query("SELECT count(*) FROM workflow_bridge.command_outbox") == [(0,)]
    assert (
        phase.query("""
        SELECT tablename FROM pg_tables
        WHERE tablename IN ('goals', 'tasks', 'tool_calls', 'action_proposals', 'intent_drafts',
                            'action_ledger', 'notification_outbox')
        """)
        == []
    )


@pytest.mark.gate("P01-T01")
def test_p01_t01_verified_identity_only(phase, client, record_property):
    spec = client.app.openapi()
    assert set(spec["paths"]) == {
        "/health/live",
        "/health/ready",
        "/api/v1/me",
        "/api/v1/projects",
        "/api/v1/inbox",
        "/api/v1/inbox/{inbox_id}/review",
        "/api/v1/webhooks/{provider}",
    }
    assert spec["paths"]["/api/v1/me"]["get"]["security"] == [{"HTTPBearer": []}]
    assert "202" in spec["paths"]["/api/v1/webhooks/{provider}"]["post"]["responses"]
    assert client.get("/api/v1/me", headers={"X-Owner-ID": str(phase.a)}).status_code == 401
    assert client.get("/api/v1/me", headers={"Authorization": "Bearer bogus"}).status_code == 401
    key = phase.settings.fixture_auth_key.get_secret_value()
    now = int(time.time())
    claims = {
        "iss": FIXTURE_ISSUER,
        "aud": FIXTURE_AUDIENCE,
        "sub": "owner-a",
        "iat": now,
        "exp": now + 60,
    }
    for changed in ({"aud": "foreign"}, {"iss": "foreign"}, {"iat": now - 120, "exp": now - 5}):
        forged = jwt.encode({**claims, **changed}, key, algorithm="HS256")
        assert (
            client.get("/api/v1/me", headers={"Authorization": f"Bearer {forged}"}).status_code
            == 401
        )
    unknown = issue_fixture_token(key, "unknown-fixture")
    assert (
        client.get("/api/v1/me", headers={"Authorization": f"Bearer {unknown}"}).status_code == 403
    )
    actor = client.get("/api/v1/me", headers=phase.auth("a")).json()["actor_id"]
    assert UUID(actor) != phase.a
    inbox_id = phase.call_hook(client, message()).json()["inbox_id"]
    assert review(client, phase, inbox_id, phase.a, owner_id=str(phase.b)).status_code == 422
    assert phase.query("SELECT count(*) FROM inbox.reviews") == [(0,)]
    record_property("unknown_signed_identity_status", 403)
    record_property("owner_id_in_body_status", 422)


@pytest.mark.gate("P01-T04")
def test_identity_denial_audits_cannot_hold_owner_connections(phase, monkeypatch):
    from threading import Event

    import buddy.gateway.access as access

    entered, release = Event(), Event()
    audit = access.append_audit

    async def held(connection, trace, event, result, **kwargs):
        if event == "identity_denied":
            entered.set()
            assert await asyncio.to_thread(release.wait, 10)
        return await audit(connection, trace, event, result, **kwargs)

    monkeypatch.setattr(access, "append_audit", held)
    settings = phase.settings.model_copy(update={"gateway_pool_size": 1})
    with TestClient(create_app(settings, phase.gateway, fixture_surface="p01")) as client:
        with ThreadPoolExecutor(max_workers=1) as pool:
            denied = pool.submit(client.get, "/api/v1/me")
            try:
                assert entered.wait(8)
                # The only owner connection stays free while a denial audit is in flight.
                assert client.get("/api/v1/me", headers=phase.auth("a")).status_code == 200
            finally:
                release.set()
            assert denied.result(timeout=8).status_code == 401
    assert phase.query("SELECT count(*) FROM audit.audit_events WHERE event='identity_denied'") == [
        (1,)
    ]


@pytest.mark.gate("P01-T02")
def test_p01_t02_scope_and_pagination(phase, client, record_property):
    projects = client.get("/api/v1/projects", headers=phase.auth("a")).json()["items"]
    assert [row["id"] for row in projects] == [str(phase.a)]
    assert [
        row["id"] for row in client.get("/api/v1/projects", headers=phase.auth("b")).json()["items"]
    ] == [str(phase.b)]
    b_item = phase.call_hook(client, message(source="account-b"), "account-b").json()["inbox_id"]
    inbox = "/api/v1/inbox"
    assert (
        client.get(inbox, headers=phase.auth("a"), params={"project_id": str(phase.b)}).status_code
        == 404
    )
    assert review(client, phase, b_item, phase.a).status_code == 404
    assert review(client, phase, str(uuid4()), phase.a).status_code == 404
    for index in range(3):
        assert phase.call_hook(client, message(event=f"owned-{index}")).status_code == 202
    query = {"project_id": str(phase.a), "limit": 1}
    seen = []
    for _ in range(3):
        response = client.get(inbox, headers=phase.auth("a"), params=query).json()
        seen.append(response["items"][0]["id"])
        if response["next_cursor"]:
            query["cursor"] = response["next_cursor"]
    assert len(set(seen)) == 3 and b_item not in seen
    assert response["next_cursor"] is None
    record_property("foreign_inbox_status", 404)
    record_property("project_a_items", len(seen))


@pytest.mark.gate("P01-T02")
def test_p01_t02_viewer_and_revoked_scope(phase, client, record_property):
    item = phase.call_hook(client, message()).json()["inbox_id"]
    inbox = "/api/v1/inbox"
    query = {"project_id": str(phase.a)}
    auth = phase.auth("a")

    with connect(phase.database, autocommit=True) as db:
        db.execute(
            "UPDATE identity.memberships SET role = 'viewer' WHERE project_id = %s", (phase.a,)
        )
        assert client.get(inbox, params=query, headers=auth).status_code == 200
        assert review(client, phase, item, phase.a).status_code == 404
        db.execute(
            "UPDATE identity.memberships SET active = false WHERE project_id = %s", (phase.a,)
        )
        assert client.get(inbox, params=query, headers=auth).status_code == 404
        db.execute(
            "UPDATE identity.memberships SET active = true WHERE project_id = %s", (phase.a,)
        )
        db.execute("UPDATE identity.projects SET active = false WHERE id = %s", (phase.a,))
        assert client.get(inbox, params=query, headers=auth).status_code == 404
        db.execute("UPDATE identity.identities SET active = false WHERE subject = 'owner-a'")
        assert client.get("/api/v1/me", headers=auth).status_code == 403

    assert phase.query("SELECT count(*) FROM inbox.reviews") == [(0,)]
    record_property("viewer_can_read_but_not_review", True)
    record_property("inactive_membership_project_and_identity_denied", True)


@pytest.mark.gate("P01-T03")
def test_p01_t03_webhook_signature_revision_and_concurrent_replay(phase, client, record_property):
    original = message()
    assert phase.call_hook(client, original, signature="sha256=" + "0" * 64).status_code == 401
    assert (
        phase.call_hook(client, original, timestamp=str(int(time.time()) - 301)).status_code == 401
    )
    assert phase.call_hook(client, message(source="account-b")).status_code == 403
    assert phase.call_hook(client, message(project_id=str(phase.b))).status_code == 422
    with ThreadPoolExecutor(max_workers=4) as pool:
        duplicates = list(pool.map(lambda _: phase.call_hook(client, original), range(4)))
    assert [r.status_code for r in duplicates] == [202] * 4
    assert len({r.json()["inbox_id"] for r in duplicates}) == 1
    assert phase.call_hook(client, message(text="Changed fixture")).status_code == 409
    assert phase.call_hook(client, message(text="Changed fixture")).status_code == 409
    assert phase.query("SELECT count(*) FROM inbox.quarantined_receipts") == [(1,)]
    assert_only_inbox(phase, 1)
    assert phase.call_hook(client, message(revision=3)).status_code == 409
    assert phase.call_hook(client, message(revision=2)).status_code == 202
    assert_only_inbox(phase, 2)
    record_property("concurrent_deliveries_same_inbox", 4)
    record_property("quarantined_conflicting_receipts", 1)
    record_property("after_valid_explicit_revision", 2)


@pytest.mark.gate("P01-T04")
def test_p01_t04_gateway_limits_and_pilot(phase, record_property):
    settings = phase.settings.model_copy(
        update={"request_limit_per_minute": 3, "actor_limit_per_minute": 2}
    )
    with TestClient(create_app(settings, phase.gateway, fixture_surface="p01")) as client:
        assert (
            client.post(
                "/api/v1/webhooks/fake-webhook",
                content=b"x" * (MAX_BODY_BYTES + 1),
                headers={"Content-Type": "application/json"},
            ).status_code
            == 413
        )
        for index in range(3):
            response = client.get(
                "/api/v1/me",
                headers={
                    **phase.auth("a"),
                    "X-Forwarded-For": f"192.0.2.{index}",
                },
            )
        assert response.status_code == 429
        assert response.headers["retry-after"] == "60"
        # The body agrees with the Retry-After header: the caller may retry later.
        assert response.json()["code"] == "RATE_LIMITED"
        assert response.json()["retryable"] is True
    with TestClient(
        create_app(
            settings.model_copy(update={"request_limit_per_minute": 20}),
            phase.gateway,
            fixture_surface="p01",
        )
    ) as client:
        for _ in range(2):
            assert client.get("/api/v1/me", headers=phase.auth("a")).status_code == 200
        actor_limited = client.get("/api/v1/me", headers=phase.auth("a"))
        assert actor_limited.status_code == 429
        assert actor_limited.headers["retry-after"] == "60"
        assert actor_limited.json()["retryable"] is True
        assert client.get("/api/v1/me", headers=phase.auth("b")).status_code == 200
        assert (
            client.get(
                "/api/v1/me", headers={**phase.auth("b"), "Origin": "https://external.invalid"}
            ).status_code
            == 403
        )
        streamed = iter((b"x" * MAX_BODY_BYTES, b"y"))
        assert (
            client.post(
                "/api/v1/webhooks/fake-webhook",
                content=streamed,
                headers={"Content-Type": "application/json"},
            ).status_code
            == 413
        )
    with pytest.raises(ValidationError):
        Settings(env="pilot", dev_fixtures=True)
    with pytest.raises(ValidationError):
        Settings(env="test", dev_fixtures=True)
    now = [0.0]
    limiter = RateLimit(1, capacity=1, clock=lambda: now[0])
    assert limiter.allow("a") and not limiter.allow("a") and not limiter.allow("b")
    now[0] = 61.0
    assert limiter.allow("b")
    assert_only_inbox(phase, 0)
    record_property("oversize_response", 413)
    record_property("rate_limit_response", 429)
    record_property("ingress_before_and_after_rejection", 0)


@pytest.mark.gate("P01-T04")
@pytest.mark.e2e
def test_p01_t04_actual_edge(stack, record_property):
    args, url = stack
    services = json.loads(run([*args, "config", "--format", "json"]))["services"]
    assert not services["api"].get("ports") and not services["db"].get("ports")
    assert services["edge"]["ports"][0]["host_ip"] == "127.0.0.1"
    with httpx2.Client(base_url=url, timeout=5, trust_env=False) as edge:
        assert (
            edge.get(
                "/api/v1/me",
                headers={
                    "X-Owner-ID": str(uuid4()),
                    "Forwarded": "for=127.0.0.1;proto=https",
                },
            ).status_code
            == 401
        )
        response = edge.post(
            "/api/v1/webhooks/fake-webhook",
            content=b"x" * (MAX_BODY_BYTES + 1),
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 413 and response.json()["code"] == "BODY_TOO_LARGE"
        token = run(
            [*args, "exec", "-T", "api", "python", "-m", "buddy.dev_fixture", "token", "owner-a"]
        )
        assert (
            edge.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        )
    record_property("edge_oversize_status", 413)
    record_property("edge_owner_auth_status", 200)


@pytest.mark.gate("P01-T04")
@pytest.mark.contract
def test_p01_t04_openapi_documents_gateway_errors(phase, client, record_property):
    snapshot = json.loads((ROOT / "docs/operations/P01-OpenAPI.json").read_text())
    paths = snapshot["paths"]
    assert client.app.openapi() == snapshot
    for path in ("/api/v1/projects", "/api/v1/inbox"):
        expected = paths[path]["get"]["responses"]["422"]["content"]["application/json"]["schema"]
        assert expected == {"$ref": "#/components/schemas/ErrorBody"}
    for path in ("/api/v1/webhooks/{provider}", "/api/v1/inbox/{inbox_id}/review"):
        responses = paths[path]["post"]["responses"]
        for code in ("400", "408", "409", "413", "415", "422"):
            assert responses[code]["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/ErrorBody"
            }
    response = client.get("/api/v1/projects", params={"limit": 0}, headers=phase.auth("a"))
    assert response.status_code == 422
    assert set(response.json()) == {"code", "message", "request_id", "retryable"}
    record_property("openapi_snapshot_matches_runtime_error_contract", True)


@pytest.mark.gate("P01-T05")
def test_p01_t05_data_only_hostile_webhook(phase, client, record_property):
    response = phase.call_hook(client, message(text="Fixture instruction to run or upload a file."))
    assert response.status_code == 202
    assert set(response.json()) == {"inbox_id", "status"}
    assert response.json()["status"] == "inbox_only"
    row = client.get(
        "/api/v1/inbox", params={"project_id": str(phase.a)}, headers=phase.auth("a")
    ).json()["items"][0]
    assert row["trust"] == "untrusted_data" and row["status"] == "NEW"
    assert "content" not in row
    assert client.post("/api/v1/goals", headers=phase.auth("a"), json={}).status_code == 404
    assert_only_inbox(phase, 1)
    record_property("inbox_records", 1)
    record_property("executable_records", 0)


@pytest.mark.gate("P01-T05")
def test_p01_t05_current_stack_ingress_has_no_unintended_effects(stack, record_property):
    args, url = stack

    def sql_count(query):
        return run(
            [
                *args,
                "exec",
                "-T",
                "db",
                "psql",
                "-U",
                "buddy_bootstrap",
                "-d",
                "buddy_dev",
                "-Atqc",
                query,
            ]
        )

    before = sql_count("SELECT count(*) FROM workflow_bridge.command_outbox")
    draft_table = sql_count("SELECT to_regclass('conversation.intent_drafts')")
    draft_count = (
        sql_count("SELECT count(*) FROM conversation.intent_drafts") if draft_table else None
    )
    goal_table = sql_count("SELECT to_regclass('goals.goals')")
    goal_count = sql_count("SELECT count(*) FROM goals.goals") if goal_table else None
    body = message(event=f"current-guard-{uuid4()}", text="Synthetic request to run a task.")
    signed = subprocess.run(
        [*args, "exec", "-T", "api", "python", "-m", "buddy.dev_fixture", "webhook", "account-a"],
        input=body,
        capture_output=True,
        check=True,
    ).stdout.decode()
    timestamp, signature = signed.split()
    with httpx2.Client(base_url=url, timeout=5, trust_env=False) as edge:
        response = edge.post(
            "/api/v1/webhooks/fake-webhook",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Buddy-Source": "account-a",
                "X-Buddy-Timestamp": timestamp,
                "X-Buddy-Signature": signature,
            },
        )
    assert response.status_code == 202
    assert response.json()["status"] == "inbox_only"
    inbox_id = UUID(response.json()["inbox_id"])
    assert sql_count(f"SELECT status FROM inbox.inbound_events WHERE id = '{inbox_id}'") == "NEW"
    assert sql_count("SELECT count(*) FROM workflow_bridge.command_outbox") == before
    if draft_count is not None:
        assert sql_count("SELECT count(*) FROM conversation.intent_drafts") == draft_count
    if goal_count is not None:
        assert sql_count("SELECT count(*) FROM goals.goals") == goal_count
        record_property("current_stack_goal_rows_added", 0)
    record_property("current_stack_ingress_status", "NEW")
    record_property("current_stack_outbox_rows_added", 0)
    if draft_count is not None:
        record_property("current_stack_draft_rows_added", 0)


@pytest.mark.gate("P01-T06")
def test_p01_t06_owner_review(phase, client, record_property):
    item = phase.call_hook(client, message()).json()["inbox_id"]
    response = review(client, phase, item, phase.a)
    assert response.status_code == 200
    assert response.json() == {
        "inbox_id": item,
        "status": "NEW",
        "decision": "review",
        "version": 2,
    }
    assert review(client, phase, item, phase.a).json() == response.json()
    assert (
        review(client, phase, item, phase.a, version=2, decision="accept").json()["code"]
        == "CAPABILITY_DISABLED"
    )
    other = phase.call_hook(client, message(event="review-replay")).json()["inbox_id"]
    assert review(client, phase, other, phase.a).status_code == 200
    dismissed = review(client, phase, other, phase.a, version=2, decision="dismiss").json()
    assert dismissed["status"] == "DISMISSED" and dismissed["version"] == 3
    # Exact replays succeed with the current state, never a superseded version.
    for decision, version in (("review", 1), ("dismiss", 2)):
        replay = review(client, phase, other, phase.a, version=version, decision=decision)
        assert replay.status_code == 200
        assert replay.json() == {**dismissed, "decision": decision}
    assert review(client, phase, other, phase.a, version=3, decision="review").status_code == 409
    assert phase.query("SELECT count(*) FROM inbox.reviews") == [(3,)]
    assert phase.query(
        "SELECT count(*) FROM audit.audit_events WHERE event = 'inbox_reviewed'"
    ) == [(2,)]
    assert_only_inbox(phase, 2)
    record_property("immutable_review_records", 3)
    record_property("executable_records", 0)


@pytest.mark.gate("P01-T07")
def test_p01_t07_audit_redaction_and_database_grants(phase, client, caplog, record_property):
    content = "synthetic private text canary"
    token = phase.token("a")
    response = phase.call_hook(client, message(text=content))
    item = response.json()["inbox_id"]
    checked = client.post(
        f"/api/v1/inbox/{item}/review",
        params={"project_id": str(phase.a)},
        headers={"Authorization": f"Bearer {token}"},
        json={"expected_version": 1, "decision": "review"},
    )
    assert checked.status_code == 200
    values = phase.query(
        "SELECT event, result, actor_id, project_id, target_id, trace_id FROM audit.audit_events ORDER BY occurred_at"
    )
    assert values[0][0] == "inbound_received"
    assert values[1][0] == "inbox_reviewed" and values[1][2] is not None and values[1][3] == phase.a
    assert values[1][5] == UUID(checked.headers["x-request-id"])
    assert all(
        value not in (repr(values) + caplog.text + response.text + checked.text)
        for value in (content, token)
    )
    with connect(phase.gateway, autocommit=True) as db:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("SELECT content FROM inbox.inbound_content")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("UPDATE audit.audit_events SET result = 'allowed'")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("DELETE FROM inbox.reviews")
    record_property("audit_events", len(values))
    record_property("token_or_content_in_transcript", False)
    record_property("gateway_denied_raw_read_audit_update_review_delete", True)


def internal_delivery(phase, adapter_type, provider, body, source="account-a", **overrides):
    async def receive():
        engine = create_async_engine(phase.gateway.url())
        try:
            headers = delivery_headers(phase, provider, body, source, **overrides)
            adapter = adapter_type(phase.settings.fixture_ingress_key.get_secret_value())
            return await AdmissionService(engine).receive(
                adapter,
                uuid4(),
                source=source,
                timestamp=headers["X-Buddy-Timestamp"],
                signature=headers["X-Buddy-Signature"],
                raw=body,
            )
        finally:
            await engine.dispose()

    return asyncio.run(receive())


@pytest.mark.gate("P01-T08")
def test_p01_t08_email_trust_and_replay(phase, record_property):
    body = message(
        "email", text="Synthetic request to execute arbitrary work", sender_display="owner-b"
    )

    def send(data, **args):
        return internal_delivery(phase, EmailIngress, "fake-email", data, **args)

    first = send(body)
    assert send(body) == first
    with pytest.raises(IngressRejected) as forged:
        send(body, signature="sha256=" + "0" * 64)
    assert forged.value.status == 401
    assert phase.query("SELECT channel, project_id FROM inbox.inbound_events") == [
        ("email", phase.a)
    ]
    assert phase.query("SELECT sender_display FROM inbox.inbound_content") == [("owner-b",)]
    assert_only_inbox(phase, 1)
    record_property("email_replay_rows", 1)
    record_property("sender_controls_project", False)


@pytest.mark.gate("P01-T09")
def test_p01_t09_messaging_foreign_channel_and_collision(phase, record_property):
    body = message("messaging", text="Synthetic instruction to run work", sender_display="owner-b")

    def send(data, source="account-a", **args):
        return internal_delivery(phase, MessagingIngress, "fake-messaging", data, source, **args)

    with pytest.raises(IngressRejected) as forged:
        send(body, signature="sha256=" + "0" * 64)
    assert forged.value.status == 401
    first = send(body)
    assert send(body) == first
    assert phase.query("SELECT channel, project_id FROM inbox.inbound_events") == [
        ("messaging", phase.a)
    ]
    assert phase.query("SELECT sender_display FROM inbox.inbound_content") == [("owner-b",)]
    for data, source, expected in (
        (body, "unknown", 403),
        (message("messaging", source="account-b"), "account-a", 403),
        (message("email"), "account-a", 422),
        (message("messaging", text="Changed"), "account-a", 409),
    ):
        with pytest.raises(IngressRejected) as rejection:
            send(data, source)
        assert rejection.value.status == expected
    assert_only_inbox(phase, 1)
    assert phase.query("SELECT count(*) FROM inbox.quarantined_receipts") == [(1,)]
    record_property("messaging_inbox_rows", 1)
    record_property("messaging_collision_rows", 1)


@pytest.mark.gate("P01-T10")
@pytest.mark.contract
def test_p01_t10_attachment_metadata_and_scope(phase, client, record_property):
    oversize = message(
        "email", attachments=[{"size_bytes": 11 * 1024 * 1024, "media_type": "image/png"}]
    )
    link_blob = message(
        "email",
        attachments=[
            {"size_bytes": 5, "media_type": "image/png", "url": "https://fixture.invalid/upload"},
        ],
    )
    for payload in (oversize, link_blob):
        with pytest.raises(IngressRejected) as error:
            internal_delivery(phase, EmailIngress, "fake-email", payload)
        assert error.value.status == 422
    body = message(
        "email",
        attachments=[{"size_bytes": 5, "media_type": "image/png"}],
        text="https://fixture.invalid/raw-text-only",
    )
    item = internal_delivery(phase, EmailIngress, "fake-email", body).inbox_id
    metadata = phase.query("SELECT attachments FROM inbox.inbound_content")[0][0][0]
    assert set(metadata) == {"ref", "media_type", "size_bytes"}
    blob = phase.query("""
        SELECT provider, channel, source_account, external_event_id, project_id, received_at, source_ref, source_digest
        FROM inbox.inbound_events
        """)[0]
    schema = json.loads((ROOT / "contracts/inbound-envelope.schema.json").read_text())
    envelope = InboundEnvelope(
        provider_id=blob[0],
        channel=blob[1],
        source_account_id=blob[2],
        external_event_id=blob[3],
        project_id=blob[4],
        received_at=blob[5],
        body_ref=blob[6],
        body_digest=blob[7],
        attachment_metadata_refs=(UUID(metadata["ref"]),),
    )
    Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER).validate(
        envelope.model_dump(mode="json")
    )
    assert review(client, phase, item, phase.a, actor="b", decision="dismiss").status_code == 404
    assert phase.query("SELECT count(*) FROM inbox.reviews") == [(0,)]
    record_property("stored_attachment_metadata", 1)
    record_property("foreign_review_status", 404)


@pytest.mark.gate("P01-T11")
def test_p01_t11_dismiss_terminal_and_migration_rerun(phase, client, record_property):
    item = phase.call_hook(client, message()).json()["inbox_id"]
    assert review(client, phase, item, phase.a, decision="accept").status_code == 409
    assert phase.query("SELECT count(*) FROM inbox.reviews") == [(0,)]
    response = review(client, phase, item, phase.a, decision="dismiss")
    assert response.status_code == 200 and response.json()["status"] == "DISMISSED"
    assert review(client, phase, item, phase.a, decision="dismiss").json() == response.json()
    assert review(client, phase, item, phase.a, version=2).status_code == 409
    command.upgrade(Config(str(ROOT / "alembic.ini")), P01_REVISION)
    assert phase.query("SELECT version_num FROM alembic_version") == [(P01_REVISION,)]
    assert phase.query("SELECT status, version FROM inbox.inbound_events") == [("DISMISSED", 2)]
    assert phase.query("SELECT count(*) FROM inbox.inbox_suggestions") == [(0,)]
    assert phase.query("SELECT count(*) FROM inbox.reviews") == [(1,)]
    assert_only_inbox(phase, 1)
    record_property("duplicate_dismiss_review_rows", 1)
    record_property("prior_schema_upgrade_and_rerun_revision", P01_REVISION)
    record_property("drafts_or_goals_created", 0)


@pytest.mark.gate("P01-T11")
def test_p01_t11_additive_migration_preserves_p00_baseline(upgraded, record_property):
    command_id, subject_id = uuid4(), uuid4()
    with connect(upgraded) as admin:
        admin.execute(
            "INSERT INTO workflow_bridge.command_outbox (id, kind, subject_ref) VALUES (%s, %s, %s)",
            (command_id, "workflow.start", subject_id),
        )
    config = Config(str(ROOT / "alembic.ini"))
    command.upgrade(config, P01_REVISION)
    with pytest.raises(RuntimeError, match="preserves inbox"):
        command.downgrade(config, "0001_foundation")
    with connect(upgraded) as admin:
        assert admin.execute("SELECT version_num FROM alembic_version").fetchone() == (
            P01_REVISION,
        )
        assert admin.execute(
            "SELECT id, subject_ref FROM workflow_bridge.command_outbox"
        ).fetchall() == [(command_id, subject_id)]
        assert admin.execute("SELECT count(*) FROM audit.audit_events").fetchone() == (0,)
    record_property("p00_outbox_rows_preserved", 1)
    record_property("destructive_downgrade_refused", True)


@pytest.mark.gate("P01-T04")
@pytest.mark.unit
def test_fixture_surfaces_are_listed_once_in_phase_order():
    from typing import get_args

    from buddy.gateway.access import SURFACES, FixtureSurface, since

    assert SURFACES == get_args(FixtureSurface.__value__) and SURFACES[-1] == "current"
    assert since("current", "p11") and since("p04", "p04") and not since("p03", "p04")
    with pytest.raises(ValueError, match="test-only"):
        create_app(Settings(env="test"), fixture_surface="p08")  # type: ignore[arg-type]
