"""P07 storage boundaries exercised under real service roles, not the bootstrap login."""

import asyncio
from typing import get_args
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from fastapi.testclient import TestClient
from p05_support import command as approval_command
from p05_support import create_action, scoped
from psycopg.errors import (
    CheckViolation,
    ForeignKeyViolation,
    InsufficientPrivilege,
    LockNotAvailable,
    UniqueViolation,
)
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.artifact_service import ArtifactService
from buddy.audit.repository import AuditEvent
from buddy.gateway.app import create_app
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import TaskRequest
from executor.service import Executor
from integrations.fake_provider import FakeMode, FakeProvider
from integrations.object_store import FixtureBlobStore

pytestmark = [pytest.mark.integration, pytest.mark.security]

REVISION = "0008_memory_artifacts"
RELATIONS = (
    "artifacts.artifacts",
    "artifacts.catalog_entries",
    "artifacts.holds",
    "artifacts.links",
    "goals.context_requirements",
    "memory.facts",
    "plans.context_bindings",
)


@pytest.mark.gate("P07-T08")
def test_fresh_owners_migration_and_audit_types(baseline, record_property):
    cfg = Config(str(ROOT / "alembic.ini"))
    command.upgrade(cfg, REVISION)
    with connect(baseline) as db:
        rows = db.execute("""
            SELECT schemaname||'.'||tablename,tableowner,rowsecurity,rolcanlogin
            FROM pg_tables JOIN pg_roles ON rolname=tableowner
            WHERE schemaname IN ('artifacts','memory') OR tablename IN
                ('context_bindings','context_requirements')
            ORDER BY 1
        """).fetchall()
        assert rows == [(r, f"buddy_{r.split('.')[0]}_owner", True, False) for r in RELATIONS]
        # This historical migration predates the P08 events. Test the complete
        # current union at the newest revision in test_target_release.py.
        p07_events = set(get_args(AuditEvent.__value__)) - {
            "verified_outcome",
            "github_receipt",
            "target_release_authorized",
            "target_released",
            "goal_limit_reached",  # migration 0035
        }
        for name in p07_events:
            db.execute(
                "INSERT INTO audit.audit_events(trace_id,event,result) VALUES (%s,%s,'allowed')",
                (uuid4(), name),
            )
        with pytest.raises(CheckViolation), db.transaction():
            db.execute("""
                INSERT INTO audit.audit_events(trace_id,event,result)
                VALUES (gen_random_uuid(),'unclassified','allowed')
            """)
        for role in ("buddy_runtime", "buddy_sandbox", "buddy_learner", "buddy_executor"):
            assert db.execute(
                """
                SELECT rolcanlogin,has_database_privilege(rolname,current_database(),'CONNECT'),
                    has_schema_privilege(rolname,'memory','USAGE'),
                    has_schema_privilege(rolname,'artifacts','USAGE')
                FROM pg_roles WHERE rolname=%s
            """,
                (role,),
            ).fetchone() == (False, False, False, False)
        record_property("fresh_rls_tables", len(rows))
        record_property("typed_audit_events", len(p07_events))


@pytest.mark.gate("P07-T08")
def test_service_boundary_and_immutable_columns(artifact_database, record_property):
    d = artifact_database
    attempts = 0
    for settings in (d.gateway, d.worker, d.relay, d.provider, d.executor):
        with connect(settings, autocommit=True) as db:
            denied = [
                *(f"DELETE FROM {r}" for r in RELATIONS),
                "UPDATE memory.facts SET trust='owner_confirmed'",
                "UPDATE memory.facts SET version=version+1",
                "UPDATE artifacts.artifacts SET sha256=repeat('0',64)",
                "UPDATE artifacts.artifacts SET backend_mode='fixture_simulated'",
                "UPDATE artifacts.artifacts SET retain_until=now()",
                "UPDATE artifacts.artifacts SET updated_at=now()",
                "UPDATE artifacts.links SET role='evidence'",
                "UPDATE artifacts.holds SET reason='audit'",
                "UPDATE artifacts.catalog_entries SET version='v2'",
                "UPDATE goals.context_requirements SET goal_id=gen_random_uuid()",
                "UPDATE plans.context_bindings SET refs='[]'",
                "UPDATE audit.audit_events SET result='allowed'",
            ]
            if settings != d.worker:
                denied.extend(
                    f"INSERT INTO {r} DEFAULT VALUES" for r in RELATIONS if r != "memory.facts"
                )
                denied.extend(
                    (
                        "SELECT * FROM artifacts.holds",
                        "SELECT * FROM goals.context_requirements",
                        "SELECT * FROM plans.context_bindings",
                        "UPDATE artifacts.artifacts SET state='ready'",
                    )
                )
            if settings != d.gateway:
                denied.extend(
                    (
                        "INSERT INTO memory.facts DEFAULT VALUES",
                        "UPDATE memory.facts SET content=NULL",
                    )
                )
            if settings not in (d.worker, d.gateway):
                denied.extend(f"SELECT * FROM {r}" for r in RELATIONS)
            for statement in denied:
                with pytest.raises(InsufficientPrivilege):
                    db.execute(statement)
                attempts += 1
    record_property("denied_sql_operations", attempts)


def owner(db, project):
    return db.execute(
        "SELECT actor_id FROM identity.memberships WHERE project_id=%s AND role='owner'", (project,)
    ).fetchone()[0]


@pytest.mark.gate("P07-T01")
def test_facts_cannot_change_provenance_or_survive_lost_ownership(artifact_database):
    d = artifact_database
    fact = uuid4()
    insert = """
        INSERT INTO memory.facts
            (id,actor_id,project_id,version,kind,topic,content,source_ref,trust,sensitivity,
             expires_at,retain_until)
        VALUES (%s,%s,%s,%s,'fact','review','fixture',gen_random_uuid(),%s,'internal',
                now()+interval '1 hour',now()+interval '1 day')
    """
    with connect(d.gateway, autocommit=True) as db, connect(d.worker) as worker:
        a, b = owner(db, d.project_a), owner(db, d.project_b)
        with pytest.raises(InsufficientPrivilege):
            db.execute(insert, (fact, a, d.project_b, 1, "untrusted"))
        with pytest.raises(CheckViolation):
            db.execute(insert, (fact, a, d.project_a, 1, "owner_confirmed"))
        db.execute(insert, (fact, a, d.project_a, 1, "untrusted"))
        with pytest.raises(CheckViolation):
            db.execute("UPDATE memory.facts SET content='rewritten' WHERE id=%s", (fact,))
        db.execute("UPDATE memory.facts SET superseded_at=now() WHERE id=%s", (fact,))
        with pytest.raises(CheckViolation):
            db.execute(insert, (fact, b, d.project_b, 2, "untrusted"))
        with pytest.raises(CheckViolation):
            db.execute(insert, (fact, a, d.project_a, 3, "untrusted"))
        db.execute(insert, (fact, a, d.project_a, 2, "untrusted"))
        assert db.execute("SELECT version FROM memory.facts ORDER BY version").fetchall() == [
            (1,),
            (2,),
        ]
        assert worker.execute("SELECT version FROM memory.facts").fetchall() == [(2,)]
        with connect(d.admin) as admin:
            admin.execute("UPDATE identity.memberships SET active=false WHERE actor_id=%s", (a,))
        for conn in (db, worker):
            assert conn.execute("SELECT * FROM memory.facts").fetchall() == []


def stage(db, project, actor, digest, *, key=None):
    artifact = uuid4()
    db.execute(
        """
        INSERT INTO artifacts.artifacts
            (id,project_id,actor_id,sha256,byte_size,media_type,object_ref,retain_until,backend_mode)
        VALUES (%s,%s,%s,%s,128,'application/json',%s,now()+interval '1 day','fixture_simulated')
    """,
        (artifact, project, actor, digest, key or f"{digest}-{artifact.hex}"),
    )
    return artifact


def ready(db, artifact):
    db.execute(
        """
        UPDATE artifacts.artifacts SET state='ready',mode='fixture_simulated',key_ref='fixture'
        WHERE id=%s
    """,
        (artifact,),
    )


@pytest.mark.gate("P07-T11")
def test_retention_serializes_against_concurrent_audit_hold(artifact_database):
    d = artifact_database
    with connect(d.worker, autocommit=True) as db:
        a = owner(db, d.project_a)
        with pytest.raises(CheckViolation):
            stage(db, d.project_a, a, "a" * 64, key="wrong-digest")
        stale = stage(db, d.project_a, a, "b" * 64)
        with connect(d.admin) as admin:
            admin.execute(
                "UPDATE artifacts.artifacts SET updated_at=now()-interval '16 minutes' WHERE id=%s",
                (stale,),
            )
        with pytest.raises(CheckViolation):
            ready(db, stale)
        artifact = stage(db, d.project_a, a, "a" * 64)
        deleting = "UPDATE artifacts.artifacts SET state='deleting' WHERE id=%s"
        with pytest.raises(CheckViolation):
            db.execute(deleting, (artifact,))
        with pytest.raises(CheckViolation):
            db.execute("UPDATE artifacts.artifacts SET state='ready' WHERE id=%s", (artifact,))
        with pytest.raises(CheckViolation):
            db.execute(
                "UPDATE artifacts.artifacts SET state='ready',mode='managed_key',key_ref='fixture' WHERE id=%s",
                (artifact,),
            )
        with connect(d.gateway) as reader:
            assert reader.execute("SELECT id FROM artifacts.artifacts").fetchall() == []
            ready(db, artifact)
            assert reader.execute("SELECT id FROM artifacts.artifacts").fetchall() == [(artifact,)]
        with pytest.raises(CheckViolation):
            db.execute(deleting, (artifact,))
        with connect(d.admin) as admin:
            admin.execute(
                "UPDATE artifacts.artifacts SET retain_until=now() WHERE id=%s", (artifact,)
            )
        with connect(d.gateway) as reader:
            assert reader.execute("SELECT id FROM artifacts.artifacts").fetchall() == []
        with connect(d.worker) as holder:
            holder.execute(
                """
                INSERT INTO artifacts.holds(artifact_id,project_id,actor_id,reason) VALUES (%s,%s,%s,'audit')
            """,
                (artifact, d.project_a, a),
            )
            db.execute("SET lock_timeout='100ms'")
            with pytest.raises(LockNotAvailable):
                db.execute(deleting, (artifact,))
        with pytest.raises(ForeignKeyViolation):
            db.execute(deleting, (artifact,))
        assert db.execute(
            "SELECT state FROM artifacts.artifacts WHERE id=%s", (artifact,)
        ).fetchone() == ("ready",)


@pytest.mark.gate("P07-T08")
def test_upgrade_preserves_history_and_checks_exact_action_chain(runtime_database, record_property):
    # The existing P05 fixture generates a real approved proposal and Tasks evidence in
    # the P06 schema. A migration cannot convert them into a P07 blob or a new action.
    d = runtime_database
    action = create_action(d, approved=True)
    history = """
        SELECT p.id,p.action_hash,p.canonical_json,p.state,a.id,r.id,r.attempt_id,r.evidence_digest
        FROM policy.action_proposals p JOIN policy.approvals a ON p.id=a.action_id
        JOIN tasks.task_results r ON (p.goal_id,p.task_id,p.plan_revision)=(r.goal_id,r.task_id,r.revision)
        WHERE p.id=%s
    """
    with connect(d.admin) as admin:
        assert admin.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0007_runtime_evidence",
        )
        before = admin.execute(history, (action,)).fetchall()
        assert len(before) == 1
        audits = admin.execute("SELECT id,event FROM audit.audit_events ORDER BY id").fetchall()
    cfg = Config(str(ROOT / "alembic.ini"))
    command.upgrade(cfg, REVISION)
    command.upgrade(cfg, REVISION)
    with connect(d.admin) as admin:
        assert admin.execute(history, (action,)).fetchall() == before
        assert (
            admin.execute("SELECT id,event FROM audit.audit_events ORDER BY id").fetchall()
            == audits
        )
        for relation in RELATIONS:
            assert admin.execute(f"SELECT count(*) FROM {relation}").fetchone() == (0,)
    with connect(d.worker, autocommit=True) as db:
        actor, goal, task, revision = db.execute(
            """
            SELECT actor_id,goal_id,task_id,plan_revision FROM policy.action_proposals WHERE id=%s
        """,
            (action,),
        ).fetchone()
        outcome, attempt, digest = before[0][-3:]
        artifact = stage(db, d.project_a, actor, digest)
        ready(db, artifact)
        chain = dict(
            artifact=artifact,
            project=d.project_a,
            actor=actor,
            digest=digest,
            goal=goal,
            task=task,
            revision=revision,
            attempt=attempt,
            outcome=outcome,
            action=action,
        )
        evidence = """
            INSERT INTO artifacts.links
              (artifact_id,project_id,actor_id,sha256,goal_id,revision,task_id,attempt_id,
               outcome_id,link_type,role)
            SELECT %(artifact)s,%(project)s,%(actor)s,%(digest)s,%(goal)s,%(revision)s,
                   %(task)s,%(attempt)s,%(outcome)s,kind,'evidence'
            FROM unnest(ARRAY['GOAL','TASK','ATTEMPT','OUTCOME']) kind
        """
        proposal = """
            INSERT INTO artifacts.links
              (artifact_id,project_id,actor_id,sha256,goal_id,revision,task_id,attempt_id,
               outcome_id,link_type,role,action_id)
            VALUES (%(artifact)s,%(project)s,%(actor)s,%(digest)s,%(goal)s,%(revision)s,
                    %(task)s,%(attempt)s,%(outcome)s,'ACTION','evidence',%(action)s)
        """
        for mismatch in (
            {"attempt": uuid4()},
            {"outcome": uuid4()},
            {"task": "inspect"},
            {"digest": "0" * 64},
            {"revision": 2},
            {"goal": uuid4()},
            {"project": d.project_b},
            {"actor": uuid4()},
        ):
            with pytest.raises(CheckViolation):
                db.execute(evidence, chain | mismatch)
        with pytest.raises(ForeignKeyViolation):
            db.execute(proposal, chain)
        assert db.execute(evidence, chain).rowcount == 4
        with pytest.raises(CheckViolation):
            db.execute(proposal, chain | {"action": uuid4()})
        assert db.execute(proposal, chain).rowcount == 1
        substitute = stage(db, d.project_a, actor, digest)
        ready(db, substitute)
        with pytest.raises(UniqueViolation):
            db.execute(evidence, chain | {"artifact": substitute})
        with connect(d.admin) as admin:
            admin.execute(
                "UPDATE artifacts.artifacts SET retain_until=now() WHERE id=%s", (artifact,)
            )
        with pytest.raises(ForeignKeyViolation):
            db.execute("UPDATE artifacts.artifacts SET state='deleting' WHERE id=%s", (artifact,))
        assert db.execute(
            "SELECT count(*) FROM artifacts.links WHERE artifact_id=%s", (artifact,)
        ).fetchone() == (5,)
    record_property("preserved_p06_audit_rows", len(audits))
    record_property("matching_immutable_links", 5)


@pytest.mark.gate("P07-T08")
@pytest.mark.parametrize("contextual", [True, False])
def test_no_effect_retry_requires_reopened_owner_wait_only_for_p07(
    artifact_database, contextual, record_property
):
    d = artifact_database
    goal = create_workflow_goal(d)

    async def scenario():
        engine = create_async_engine(d.worker.url(), hide_parameters=True)
        executor_db = create_async_engine(d.executor.url(), hide_parameters=True)
        try:
            store = ArtifactService(engine, FixtureBlobStore()) if contextual else None
            activities = GoalActivities(
                engine, fixture=FixtureBehavior(fake_publish=True), artifacts=store
            )
            await activities.load_plan(str(goal))
            for task in ("inspect", "verify"):
                assert (await activities.run_task(TaskRequest(str(goal), 1, task))).verified
            wait = await activities.refresh_goal(str(goal))
            assert wait.wait_reason == "ACTION_APPROVAL"
            action = UUID(wait.action_id)
            path = f"/api/v1/actions/{action}"
            execute = Executor(
                executor_db, FakeProvider(d.provider.url(), FakeMode.DEFINITE_FAILURE)
            )
            with TestClient(create_app(d.settings, d.gateway)) as api:
                args = scoped(d)

                def approve(command, status):
                    response = api.post(path + "/approval", json=command, **args)
                    assert response.status_code == status, response.status_code

                info = api.get(path, **args)
                assert info.status_code == 200
                args["headers"]["Idempotency-Key"] = str(uuid4())
                approve(approval_command(info.json()), 202)
                assert (await activities.refresh_goal(str(goal))).wait_reason is None
                assert await execute.execute(str(action)) == "FAILED_DEFINITE"
                with connect(d.admin) as db:
                    assert db.execute(
                        "SELECT status FROM goals.goals WHERE id=%s", (goal,)
                    ).fetchone() == ("RUNNING",)
                    assert db.execute(
                        "SELECT state,retryable,attempt_no FROM executor.action_ledger WHERE action_id=%s",
                        (action,),
                    ).fetchone() == ("FAILED_DEFINITE", True, 1)
                info = api.get(path, **args)
                assert info.status_code == 200
                retry = approval_command(info.json())
                pair = (action, retry["expected_version"])
                args["headers"]["Idempotency-Key"] = str(uuid4())
                with connect(d.gateway, autocommit=True) as gateway:
                    with pytest.raises(InsufficientPrivilege):
                        gateway.execute("SELECT policy.can_reopen_retry(%s,%s)", pair)
                    assert gateway.execute(
                        "SELECT policy.retry_allowed(%s,%s)", pair
                    ).fetchone() == (not contextual,)
                    assert gateway.execute(
                        "SELECT policy.retry_allowed(%s,%s)",
                        (action, retry["expected_version"] - 1),
                    ).fetchone() == (False,)
                if contextual:
                    approve(retry, 409)
                    assert await execute.execute(str(action)) == "FAILED_DEFINITE"
                    with connect(d.admin) as db:
                        assert db.execute(
                            "SELECT count(*) FROM policy.approvals WHERE action_id=%s", (action,)
                        ).fetchone() == (1,)
                    assert (
                        await activities.refresh_goal(str(goal))
                    ).wait_reason == "ACTION_APPROVAL"
                    with connect(d.admin) as db:
                        assert db.execute(
                            "SELECT status FROM goals.goals WHERE id=%s", (goal,)
                        ).fetchone() == ("WAITING_OWNER",)
                    with connect(d.gateway) as gateway:
                        assert gateway.execute(
                            "SELECT policy.retry_allowed(%s,%s)", pair
                        ).fetchone() == (True,)
                approve(retry, 202)
                if contextual:
                    assert await execute.execute(str(action)) == "FAILED_DEFINITE"
                    with connect(d.admin) as db:
                        assert db.execute(
                            "SELECT count(*) FROM executor.action_attempts WHERE action_id=%s",
                            (action,),
                        ).fetchone() == (1,)
                with connect(d.admin) as db:
                    assert db.execute(
                        "SELECT count(*) FROM policy.approvals WHERE action_id=%s", (action,)
                    ).fetchone() == (2,)
                record_property(
                    "early_retry_approval", "denied" if contextual else "legacy_allowed"
                )
        finally:
            await executor_db.dispose()
            await engine.dispose()

    asyncio.run(scenario())
