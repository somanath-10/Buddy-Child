"""Automatic erasure on the current schema, through its dedicated least-privilege login."""

import asyncio
import json
import logging
import os
import secrets
import subprocess
import sys

import psycopg
import pytest
from conftest import ROOT, connect
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from test_access import message
from test_conversation_gate import decision, make_phase, suggestion

from buddy import local_migrate
from buddy.gateway.app import create_app
from buddy.retention import worker as retention

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P07-T06")]
ROLE = "buddy_retention_service"
MARKER = "synthetic-private-marker"


@pytest.fixture
def phase(upgraded):
    return make_phase(upgraded, "head")


@pytest.fixture
def service(phase):
    password = secrets.token_hex(32)
    with connect(phase.database) as admin:
        admin.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(ROLE), sql.Literal(password))
        )
    return phase.database.model_copy(update={"user": ROLE, "password": SecretStr(password)})


def sweep(service, batch=100, drain=None):
    async def run():
        engine = create_async_engine(service.url(), hide_parameters=True)
        try:
            job = retention.RetentionWorker(engine, batch=batch)
            if drain is not None:
                original = job._drain
                job._drain = lambda function: drain(original, function)
            return await job.sweep()
        finally:
            await engine.dispose()

    return asyncio.run(run())


def age(phase, inbox_id, interval="2 minutes"):
    with connect(phase.database) as admin:
        admin.execute(
            "UPDATE inbox.inbound_events SET retain_until=now()-%s::interval WHERE id=%s",
            (interval, inbox_id),
        )


def deliver(client, phase, event):
    body = message(
        event=event,
        text=MARKER,
        sender_display=MARKER,
        attachments=[{"media_type": "text/plain", "size_bytes": 3}],
    )
    response = phase.call_hook(client, body)
    assert response.status_code == 202
    return response.json()["inbox_id"], body


def seed_fact(phase, *, due):
    with connect(phase.database) as admin:
        admin.execute(
            """
            INSERT INTO memory.facts(id,actor_id,project_id,version,kind,topic,content,source_ref,
                trust,sensitivity,created_at,expires_at,retain_until)
            SELECT gen_random_uuid(),actor_id,project_id,1,'fact','note',%s,gen_random_uuid(),
                'untrusted','private',now()-interval '3 days',now()-interval '2 days',
                now()+ %s * interval '1 day'
            FROM identity.memberships WHERE project_id=%s
            """,
            (MARKER, -1 if due else 1, phase.b),
        )


def test_expired_text_is_erased_once_and_provenance_is_kept(phase, service, caplog):
    caplog.set_level(logging.INFO, logger="buddy.retention")
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        expired, body = deliver(client, phase, "expired")
        live, _ = deliver(client, phase, "live")
        grace, _ = deliver(client, phase, "grace")
        accepted = suggestion(client, phase, MARKER)
        draft = decision(client, phase, accepted["id"], "accepted").json()["draft_id"]
        provenance = phase.query("""
            SELECT id,source_ref,source_digest,external_event_id,version,status,attachment_count
            FROM inbox.inbound_events ORDER BY id
        """)
        refs = phase.query("SELECT source_ref,attachments FROM inbox.inbound_content ORDER BY 1")
        age(phase, expired)
        age(phase, accepted["inbox_id"])
        age(phase, grace, "10 seconds")
        seed_fact(phase, due=True)
        seed_fact(phase, due=False)

        assert sweep(service) == ({"inbox_messages": 2}, False)
        assert sweep(service) == ({"inbox_messages": 0}, False)

        assert phase.query("""
            SELECT e.id::text,c.content,c.sender_display FROM inbox.inbound_events e
            JOIN inbox.inbound_content c USING (source_ref) WHERE e.text_redacted_at IS NOT NULL
            ORDER BY 1
        """) == [(i, "", None) for i in sorted((expired, accepted["inbox_id"]))]
        assert phase.query("SELECT count(*) FROM inbox.inbound_content WHERE content<>''") == [(2,)]
        assert phase.query("SELECT payload,status,draft_id::text FROM inbox.inbox_suggestions") == [
            ({}, "ACCEPTED", draft)
        ]
        assert provenance == phase.query("""
            SELECT id,source_ref,source_digest,external_event_id,version,status,attachment_count
            FROM inbox.inbound_events ORDER BY id
        """)
        assert refs == phase.query(
            "SELECT source_ref,attachments FROM inbox.inbound_content ORDER BY 1"
        )
        # Memory erasure was not part of the owner's approval.
        assert phase.query("SELECT count(*) FROM memory.facts WHERE content IS NOT NULL") == [(2,)]
        assert phase.query("""
            SELECT event,count(*),count(DISTINCT target_id) FROM audit.audit_events
            WHERE event IN ('inbox_text_expired','memory_expired') GROUP BY 1 ORDER BY 1
        """) == [("inbox_text_expired", 2, 2)]

        # A repeated delivery still deduplicates and never restores the text.
        assert phase.call_hook(client, body).json()["inbox_id"] == expired
        page = client.get(
            "/api/v1/inbox", headers=phase.auth("a"), params={"project_id": str(phase.a)}
        ).json()
        assert [row["id"] for row in page["items"]] == [live]
        assert (
            client.get(
                f"/api/v1/intent-drafts/{draft}",
                headers=phase.auth("a"),
                params={"project_id": str(phase.a)},
            ).status_code
            == 200
        )
    assert MARKER not in caplog.text
    assert [json.loads(r.message) for r in caplog.records if r.name == "buddy.retention"] == [
        {"event": "expired_text_erased", "inbox_messages": 2}
    ]


def test_conversation_text_without_a_deadline_is_untouched(phase, service):
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        created = client.post(
            "/api/v1/intent-drafts",
            headers=phase.auth("a"),
            json={"project_id": str(phase.a), "owner_words": MARKER},
        )
        assert created.status_code == 201
    with connect(phase.database) as admin:
        admin.execute("UPDATE conversation.messages SET created_at=now()-interval '5 years'")
    sweep(service)
    assert phase.query("SELECT owner_words FROM conversation.messages") == [(MARKER,)]


def test_batches_are_bounded_and_skip_rows_in_use(phase, service):
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        items = [deliver(client, phase, f"batch-{n}")[0] for n in range(5)]
    for item in items:
        age(phase, item)
    with connect(service) as conn:
        for limit, expected in ((0, 0), (-1, 0), (None, None)):
            assert conn.execute(
                "SELECT inbox.redact_expired_text(%s::int)", (limit,)
            ).fetchone() == (expected,)
    with connect(phase.database) as holder:
        holder.execute("SELECT FROM inbox.inbound_events WHERE id=%s FOR UPDATE", (items[0],))
        assert sweep(service, batch=2)[0]["inbox_messages"] == 4
    assert sweep(service, batch=2)[0]["inbox_messages"] == 1


def test_role_can_only_execute_its_function(phase, service):
    with connect(service, autocommit=True) as conn:
        for statement in (
            "SELECT * FROM inbox.inbound_content",
            "SELECT id FROM inbox.inbound_events",
            "DELETE FROM inbox.inbound_content",
            "UPDATE inbox.inbound_events SET retain_until=now()",
            "SELECT * FROM memory.facts",
            "SELECT * FROM conversation.messages",
            "SELECT * FROM audit.audit_events",
            "INSERT INTO audit.audit_events(trace_id,event,result) "
            "VALUES (gen_random_uuid(),'memory_expired','allowed')",
            "SELECT inbox.read_inbound_body(gen_random_uuid(),gen_random_uuid(),gen_random_uuid())",
            "SET ROLE buddy_inbox_owner",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
    assert phase.query(
        """
        SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND has_function_privilege(%s,p.oid,'EXECUTE')
          AND NOT has_function_privilege('public',p.oid,'EXECUTE') ORDER BY 1
        """,
        (ROLE,),
    ) == [
        ("erasable_text",),
        ("erase_drafts",),
        ("erase_messages",),
        ("redact_expired_text",),
    ]
    for role in ("buddy_gateway", "buddy_workflow_worker", "public"):
        assert phase.query(
            "SELECT has_function_privilege(%s,'inbox.redact_expired_text(integer)','EXECUTE')",
            (role,),
        ) == [(False,)]
    assert phase.query(
        "SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls FROM pg_roles "
        "WHERE rolname=%s",
        (ROLE,),
    ) == [(False,)]


def test_a_failed_sweep_is_reported_without_text(phase, service, caplog):
    async def drain(original, function):
        raise OSError(MARKER)

    with pytest.raises(retention.SweepIncomplete):
        sweep(service, drain=drain)
    assert "OSError" in caplog.text and MARKER not in caplog.text


def test_worker_backs_off_and_stops(monkeypatch):
    stop = asyncio.Event()
    delays = []
    outcomes = iter([False, False, True])

    class Job(retention.RetentionWorker):
        async def sweep(self):
            if len(delays) == 3:
                stop.set()
            if not next(outcomes, True):
                raise retention.SweepIncomplete
            return {}, False

    def timeout(delay):
        delays.append(delay)
        return original(0.001)

    original = asyncio.timeout
    monkeypatch.setattr(retention.asyncio, "timeout", timeout)
    asyncio.run(Job(None).run(stop))
    assert delays[:3] == [30.0, 60.0, 3600.0]


def test_command_line_check_and_once(phase, service):
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        inbox_id, _ = deliver(client, phase, "cli")
    age(phase, inbox_id)

    def command(*args, **overrides):
        env = {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(ROOT / "src"),
            "BUDDY_ENV": "dev",
            "BUDDY_DB_HOST": service.host,
            "BUDDY_DB_PORT": str(service.port),
            "BUDDY_DB_NAME": service.name,
            "BUDDY_DB_USER": ROLE,
            "BUDDY_DB_PASSWORD": service.password.get_secret_value(),
            **overrides,
        }
        return subprocess.run(
            [sys.executable, "-m", "buddy.retention.worker", *args],
            env=env,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )

    assert command("--check").returncode == 0
    assert phase.query("SELECT count(*) FROM inbox.inbound_content WHERE content<>''") == [(1,)]
    once = command("--once")
    assert once.returncode == 0 and MARKER not in once.stdout + once.stderr
    assert json.loads(once.stdout) == {
        "inbox_messages": 1,
        "more_due": False,
    }
    for overrides in (
        {"BUDDY_DB_USER": "buddy_gateway"},
        {"BUDDY_DB_PASSWORD": ""},
        {"BUDDY_DB_PASSWORD": "0" * 64},
        {"BUDDY_DB_HOST": "db.example.test"},
    ):
        failed = command("--check", **overrides)
        assert failed.returncode == 1
        assert failed.stderr.strip() == "expired text cleanup unavailable"


def test_local_migration_provisions_the_optional_login(baseline, monkeypatch):
    monkeypatch.chdir(ROOT)
    for name in ("GATEWAY", "WORKER", "RELAY", "EXECUTOR", "FAKE_PROVIDER", "FAKE_READER"):
        monkeypatch.setenv(f"BUDDY_LOCAL_{name}_PASSWORD", secrets.token_hex(32))
    monkeypatch.delenv("BUDDY_LOCAL_RETENTION_PASSWORD", raising=False)
    local_migrate.main()  # An older credential file must still migrate.
    password = secrets.token_hex(32)
    monkeypatch.setenv("BUDDY_LOCAL_RETENTION_PASSWORD", password)
    local_migrate.main()
    login = baseline.model_copy(update={"user": ROLE, "password": SecretStr(password)})
    assert sweep(login) == ({"inbox_messages": 0}, False)


def test_conversations_are_erased_only_on_request(phase, service):
    def erase(apply):
        async def scenario():
            engine = create_async_engine(service.url(), hide_parameters=True)
            try:
                return await retention.RetentionWorker(engine, batch=1).conversations(apply=apply)
            finally:
                await engine.dispose()

        return asyncio.run(scenario())

    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        made = [
            client.post(
                "/api/v1/intent-drafts",
                headers=phase.auth("a"),
                json={"project_id": str(phase.a), "owner_words": f"{MARKER} {n}"},
            ).json()
            for n in range(3)
        ]
        with connect(phase.database) as admin:
            admin.execute(
                "UPDATE conversation.intent_drafts SET status='COMMITTED' WHERE id=%s",
                (made[0]["id"],),
            )
        kept = phase.query(f"SELECT * FROM conversation.intent_drafts WHERE id='{made[0]['id']}'")
        assert erase(False) == {"messages": 3, "drafts": 2}
        assert phase.query(
            "SELECT count(*) FROM conversation.messages WHERE owner_words='[erased]'"
        ) == [(0,)]
        assert erase(True) == {"messages": 3, "drafts": 2}
        assert erase(True) == {"messages": 0, "drafts": 0}
        assert phase.query("SELECT DISTINCT owner_words FROM conversation.messages") == [
            ("[erased]",)
        ]
        assert kept == phase.query(
            f"SELECT * FROM conversation.intent_drafts WHERE id='{made[0]['id']}'"
        )
        assert phase.query("""
            SELECT DISTINCT intent,target,criteria,ambiguities,status
            FROM conversation.intent_drafts WHERE text_erased_at IS NOT NULL
        """) == [("clarify", None, [], [], "CLARIFY")]
        page = client.get(
            "/api/v1/intent-drafts", headers=phase.auth("a"), params={"project_id": str(phase.a)}
        )
        assert page.status_code == 200 and MARKER not in page.text
        assert len(page.json()["items"]) == 3
        stale = client.patch(
            f"/api/v1/intent-drafts/{made[1]['id']}",
            headers=phase.auth("a"),
            params={"project_id": str(phase.a)},
            json={"expected_version": made[1]["version"], "intent": "clarify"},
        )
        assert stale.status_code == 409
    assert phase.query(
        "SELECT count(*) FROM audit.audit_events WHERE event='conversation_text_erased'"
    ) == [(5,)]


def erase_conversations(service, **options):
    async def scenario():
        engine = create_async_engine(service.url(), hide_parameters=True)
        try:
            return await retention.RetentionWorker(engine).conversations(**options)
        finally:
            await engine.dispose()

    return asyncio.run(scenario())


def draft(client, phase):
    return client.post(
        "/api/v1/intent-drafts",
        headers=phase.auth("a"),
        json={"project_id": str(phase.a), "owner_words": MARKER},
    ).json()


def test_text_in_use_is_reported_as_remaining_not_as_erased(phase, service, monkeypatch, caplog):
    monkeypatch.setattr(retention, "ERASE_RETRY_SECONDS", (0.0,))
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        draft(client, phase)
    with connect(phase.database) as holder:
        holder.execute("SELECT FROM conversation.messages FOR UPDATE")
        with pytest.raises(retention.SweepIncomplete):
            erase_conversations(service, apply=True)
    assert '"messages": 1' in caplog.text and MARKER not in caplog.text
    assert erase_conversations(service, apply=True) == {"messages": 1, "drafts": 0}


def test_text_added_after_an_erasure_can_be_erased_again(phase, service):
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        made = draft(client, phase)
        assert erase_conversations(service, apply=True) == {"messages": 1, "drafts": 1}
        edited = client.patch(
            f"/api/v1/intent-drafts/{made['id']}",
            headers=phase.auth("a"),
            params={"project_id": str(phase.a)},
            json={
                "expected_version": made["version"] + 1,
                "intent": "clarify",
                "criteria": [MARKER],
            },
        )
        assert edited.status_code == 200, edited.text
    assert erase_conversations(service, apply=False) == {"messages": 0, "drafts": 1}
    assert erase_conversations(service, apply=True) == {"messages": 0, "drafts": 1}
    assert phase.query("SELECT criteria FROM conversation.intent_drafts") == [([],)]
