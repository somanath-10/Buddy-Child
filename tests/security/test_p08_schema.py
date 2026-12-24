"""PostgreSQL checks for the P08 trust boundaries, migration and existing history."""

import asyncio
from typing import get_args
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_runtime_goal
from p05_support import create_action
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p08_support import publication
from psycopg.errors import CheckViolation, InsufficientPrivilege
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.audit.repository import AuditEvent
from executor.service import Executor
from integrations.fake_provider import FakeProvider

pytestmark = [pytest.mark.integration, pytest.mark.security]
REVISION = "0009_github_publication"
TABLES = (
    "goals.github_publish_requirements",
    "artifacts.github_actions",
    "executor.github_receipts",
    "verification.verified_outcomes",
    "fake_provider.github_effects",
    "fake_provider.github_bases",
)


@pytest.mark.gate("P08-T09")
def test_fresh_migration_owners_and_audit_union(baseline, record_property):
    command.upgrade(Config(str(ROOT / "alembic.ini")), REVISION)
    with connect(baseline) as db:
        for table in TABLES:
            assert db.execute(
                """
                SELECT r.rolname,r.rolcanlogin FROM pg_class c
                JOIN pg_roles r ON r.oid=c.relowner WHERE c.oid=%s::regclass
                """,
                (table,),
            ).fetchone() == (f"buddy_{table.split('.')[0]}_owner", False)
        kinds = set(get_args(AuditEvent.__value__)) - {
            "target_release_authorized",
            "target_released",
            "goal_limit_reached",  # migration 0035
        }
        for event in kinds:
            db.execute(
                "INSERT INTO audit.audit_events(trace_id,event,result) VALUES (%s,%s,'allowed')",
                (uuid4(), event),
            )
        with pytest.raises(CheckViolation), db.transaction():
            db.execute("""
                INSERT INTO audit.audit_events(trace_id,event,result)
                VALUES (gen_random_uuid(),'unchecked_github_operation','allowed')
            """)
        assert db.execute("SELECT count(*) FROM audit.audit_events").fetchone() == (len(kinds),)
        record_property("p08_audit_kinds", len(kinds))


@pytest.mark.gate("P08-T09")
def test_preserves_prior_approval_and_no_implicit_github_upgrade(artifact_database):
    d = artifact_database
    action = create_action(d, approved=True)
    query = """
        SELECT p.id,p.canonical_json,p.action_hash,p.state,a.id,a.action_hash
        FROM policy.action_proposals p JOIN policy.approvals a ON a.action_id=p.id
        WHERE p.id=%s
    """
    with connect(d.admin) as db:
        before = db.execute(query, (action,)).fetchall()
        assert len(before) == 1
    cfg = Config(str(ROOT / "alembic.ini"))
    command.upgrade(cfg, REVISION)
    command.upgrade(cfg, REVISION)
    with connect(d.admin) as db:
        assert db.execute(query, (action,)).fetchall() == before
        assert db.execute("SELECT operation FROM policy.action_proposals").fetchall() == [
            ("fake_publish",)
        ]
        for table in TABLES[:-1]:
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)

    async def legacy_execute():
        engine = create_async_engine(d.executor.url(), hide_parameters=True)
        try:
            executor = Executor(engine, FakeProvider(d.provider.url()))
            assert await executor.execute(str(action)) == "SUCCEEDED"
            assert await executor.execute(str(action)) == "SUCCEEDED"
        finally:
            await engine.dispose()

    asyncio.run(legacy_execute())
    with connect(d.admin) as db:
        assert db.execute("SELECT action_id FROM fake_provider.effects").fetchall() == [(action,)]
        assert db.execute("SELECT count(*) FROM executor.github_receipts").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM fake_provider.github_effects").fetchone() == (0,)


@pytest.mark.gate("P08-T01")
def test_no_privilege_leak_or_implicit_runtime_proof(github_database, record_property):
    d = github_database
    goal = create_runtime_goal(d)
    with connect(d.admin) as db:
        actor = db.execute("SELECT actor_id FROM goals.goals WHERE id=%s", (goal,)).fetchone()[0]
    denied = 0
    for service in (d.gateway, d.worker, d.executor, d.relay, d.provider, d.github_reader):
        with connect(service, autocommit=True) as db:
            checks = [f"DELETE FROM {table}" for table in TABLES]
            checks.extend(
                [
                    "UPDATE policy.action_proposals SET canonical_json='{}'",
                    "UPDATE policy.action_proposals SET operation=DEFAULT",
                    "UPDATE fake_provider.github_bases SET base_sha=repeat('0',40)",
                    "UPDATE fake_provider.github_effects SET branch='main'",
                    "INSERT INTO artifacts.github_actions DEFAULT VALUES",
                    "INSERT INTO executor.github_receipts DEFAULT VALUES",
                    "UPDATE verification.verified_outcomes SET label='success'",
                ]
            )
            if service != d.worker:
                checks.extend(
                    [
                        "SELECT * FROM tasks.runtime_evidence",
                        "SELECT * FROM tasks.runtime_specs",
                        "SELECT * FROM verification.verified_outcomes",
                        "INSERT INTO verification.verified_outcomes DEFAULT VALUES",
                        "INSERT INTO goals.github_publish_requirements DEFAULT VALUES",
                    ]
                )
            if service != d.provider:
                checks.append("INSERT INTO fake_provider.github_effects DEFAULT VALUES")
            if service not in (d.provider, d.github_reader):
                checks.append("SELECT * FROM fake_provider.github_effects")
            for query in checks:
                with pytest.raises(InsufficientPrivilege):
                    db.execute(query)
                denied += 1
            if service in (d.gateway, d.worker, d.executor):
                assert (
                    db.execute(
                        "SELECT * FROM policy.github_proof(%s,%s,%s,1)", (d.project_a, actor, goal)
                    ).fetchall()
                    == []
                )
    with connect(d.worker, autocommit=True) as db:
        db.execute("INSERT INTO goals.context_requirements VALUES (%s,'managed_key')", (goal,))
        with connect(d.worker) as other:
            other.execute("INSERT INTO goals.github_publish_requirements VALUES (%s)", (goal,))
            # P05 must refuse this isolated runtime goal even when the Git pin
            # is invisible in another transaction. No check-then-insert race.
            assert db.execute("SELECT * FROM goals.github_publish_requirements").fetchall() == []
            with pytest.raises(InsufficientPrivilege):
                db.execute("INSERT INTO goals.fixture_publish_requirements VALUES (%s)", (goal,))
        assert db.execute("SELECT * FROM goals.github_publish_requirements").fetchall() == [(goal,)]
        with pytest.raises(InsufficientPrivilege):
            db.execute("INSERT INTO goals.fixture_publish_requirements VALUES (%s)", (goal,))
    assert create_action(d)  # The separate, non-runtime P05 fixture remains available.
    record_property("p08_denied_sql_operations", denied)


@pytest.mark.gate("P08-T05")
def test_private_proof_fails_closed_on_storage_or_attempt_drift(
    github_database, encrypted_blobs, record_property
):
    d = github_database

    async def stage():
        async with publication(d, encrypted_blobs) as app:
            return await app.create()

    goal = asyncio.run(stage())
    proof = "SELECT * FROM policy.github_proof(%s,%s,%s,1)"
    with connect(d.admin) as db:
        actor = db.execute("SELECT actor_id FROM goals.goals WHERE id=%s", (goal,)).fetchone()[0]
    scope = (d.project_a, actor, goal)
    for account in (d.worker, d.gateway, d.executor):
        with connect(account) as conn:
            assert conn.execute(proof, (d.project_b, actor, goal)).fetchall() == []
            assert conn.execute(proof, (d.project_a, uuid4(), goal)).fetchall() == []
            reviewer = conn.execute(proof, scope).fetchall()
            assert len(reviewer) == 1
            assert reviewer[0][-2:] == (None, None)

    changes = [
        "UPDATE tasks.task_results SET evidence_digest=repeat('0',64) WHERE task_id='patch'",
        "UPDATE tasks.runtime_specs SET spec=spec-'scope_digest' WHERE task_id='verify'",
        "UPDATE tasks.runtime_evidence SET output_digest=repeat('0',64)",
        "UPDATE tasks.tasks SET fence=fence+1 WHERE task_id='verify'",
        "UPDATE artifacts.artifacts SET retain_until=clock_timestamp()",
        "UPDATE identity.memberships SET active=false",
        """
        INSERT INTO memory.facts(id,actor_id,project_id,version,kind,topic,content,
            source_ref,trust,sensitivity,expires_at,retain_until)
        SELECT gen_random_uuid(),actor_id,project_id,1,'instruction','deploy','true',
            gen_random_uuid(),'owner_confirmed','internal',now()+interval '1 hour',now()+interval '2 hours'
        FROM goals.goals
        """,
    ]
    with connect(d.admin, autocommit=True) as admin:
        for update in changes:
            with admin.transaction(force_rollback=True):
                assert admin.execute(update).rowcount > 0
                assert admin.execute(proof, scope).fetchall() == []
        assert admin.execute(proof, scope).fetchall() == reviewer
    record_property("stale_or_invalid_proofs_denied", len(changes))
