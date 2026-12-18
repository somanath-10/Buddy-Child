"""P04 upgrade, DB lock/authorization boundaries and causal approval signals."""

import asyncio
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from p05_support import advance, create_action
from psycopg.errors import (
    CheckViolation,
    ForeignKeyViolation,
    InsufficientPrivilege,
    LockNotAvailable,
)
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.policy.fixtures import seed_fake_policy
from executor import ledger

pytestmark = [pytest.mark.integration, pytest.mark.security]


@pytest.mark.gate("P05-T07")
def test_upgrade_keeps_history_and_closed_defaults(
    workflow_database, workflow_goal, record_property
):
    db = workflow_database
    history = """
        SELECT g.id, g.status, g.version, g.draft_digest, c.id, c.subject_ref, d.signal_kind
        FROM goals.goals g JOIN workflow_bridge.deliveries d ON d.goal_id=g.id
        JOIN workflow_bridge.command_outbox c ON c.id=d.command_id
    """
    with connect(db.worker) as conn:
        assert conn.execute(
            "SELECT to_regclass('goals.fixture_publish_requirements')"
        ).fetchone() == (None,)
        assert conn.execute("SELECT to_regclass('policy.action_proposals')").fetchone() == (None,)
    with connect(db.admin) as conn:
        before = conn.execute(history).fetchall()
        assert before[0][0] == workflow_goal
    cfg = Config(str(ROOT / "alembic.ini"))
    command.upgrade(cfg, "0006_policy_executor")
    command.upgrade(cfg, "0006_policy_executor")
    with connect(db.admin) as conn:
        assert conn.execute(history).fetchall() == before
        assert conn.execute("""
            SELECT (SELECT count(*) FROM policy.settings),
                (SELECT count(*) FROM goals.fixture_publish_requirements),
                (SELECT count(*) FROM policy.approvals),
                (SELECT count(*) FROM executor.action_ledger),
                (SELECT count(*) FROM fake_provider.effects)
        """).fetchone() == (0, 0, 0, 0, 0)
        conn.execute("INSERT INTO policy.settings(project_id) VALUES (%s)", (db.project_a,))
        seed_fake_policy(conn)
        assert conn.execute(
            "SELECT enabled,kill_switch,targets FROM policy.settings WHERE project_id=%s",
            (db.project_a,),
        ).fetchone() == (False, True, [])
    with connect(db.gateway) as conn:
        cmd = before[0][4]
        assert conn.execute(
            "SELECT workflow_bridge.enqueue(%s,%s,'workflow.start',%s,NULL)",
            (cmd, workflow_goal, workflow_goal),
        ).fetchone() == (cmd,)
    record_property("preserved_p04_start_commands", len(before))
    record_property("automatic_policy_enrollments", 0)


@pytest.mark.gate("P05-T07")
def test_no_authority_substitution(action_database, record_property):
    db = action_database
    common = (
        "UPDATE policy.settings SET enabled=true",
        "UPDATE policy.action_proposals SET action_hash=repeat('a',64)",
        "UPDATE policy.approvals SET decision='approve'",
        "DELETE FROM policy.approvals",
        "UPDATE workflow_bridge.deliveries SET approval_event_id=gen_random_uuid()",
        "SELECT workflow_bridge.enqueue_workflow(NULL,NULL,NULL,NULL,NULL)",
    )
    no_executor = (
        "INSERT INTO executor.action_ledger DEFAULT VALUES",
        "SELECT claim_token FROM executor.action_ledger",
        "UPDATE executor.action_attempts SET state='SUCCEEDED'",
        "DELETE FROM executor.resource_claims",
        "SELECT nextval('executor.fences')",
    )
    no_owner = ("INSERT INTO policy.approvals DEFAULT VALUES",)
    non_policy = (
        "INSERT INTO policy.action_proposals DEFAULT VALUES",
        "UPDATE policy.action_proposals SET version=version+1",
        "UPDATE goals.goals SET status='COMPLETED'",
        "UPDATE tasks.tasks SET status='COMPLETED'",
        "UPDATE plans.plan_revisions SET status='ACTIVE'",
        "SELECT workflow_bridge.enqueue(NULL,NULL,NULL,NULL,NULL)",
    )
    attempts = 0
    for identity, denied in (
        (db.gateway, no_executor + ("SELECT action_id FROM executor.action_ledger",)),
        (db.worker, no_owner + no_executor),
        (db.executor, no_owner + non_policy),
        (db.provider, no_owner + non_policy + no_executor),
        (db.relay, no_owner + non_policy + no_executor),
    ):
        with connect(identity, autocommit=True) as conn:
            for statement in common + denied:
                with pytest.raises(InsufficientPrivilege):
                    conn.execute(statement)
                attempts += 1
    record_property("denied_privilege_substitutions", attempts)


@pytest.mark.gate("P05-T03")
def test_scoped_locks_pin_identity_settings_and_goal(action_database):
    db = action_database
    goal = create_workflow_goal(db)
    with connect(db.admin) as admin:
        actor = admin.execute("SELECT actor_id FROM goals.goals WHERE id=%s", (goal,)).fetchone()[0]
    lock = "SELECT policy.lock_scope(%s,%s,%s)"
    scope = (db.project_a, actor, goal)
    with connect(db.executor) as executor, connect(db.admin, autocommit=True) as admin:
        assert executor.execute(lock, (db.project_b, actor, goal)).fetchone() == (False,)
        assert executor.execute(lock, scope).fetchone() == (True,)
        admin.execute("SET lock_timeout = '100ms'")
        for query, key in (
            ("SELECT 1 FROM identity.projects WHERE id=%s FOR UPDATE", db.project_a),
            ("SELECT 1 FROM identity.identities WHERE id=%s FOR UPDATE", actor),
            ("SELECT 1 FROM identity.memberships WHERE actor_id=%s FOR UPDATE", actor),
            ("SELECT 1 FROM policy.settings WHERE project_id=%s FOR UPDATE", db.project_a),
            ("SELECT 1 FROM goals.goals WHERE id=%s FOR UPDATE", goal),
        ):
            with pytest.raises(LockNotAvailable):
                admin.execute(query, (key,))
        executor.commit()
        admin.execute("UPDATE identity.memberships SET active=false WHERE actor_id=%s", (actor,))
        assert executor.execute(lock, scope).fetchone() == (False,)


@pytest.mark.gate("P05-T12")
def test_approval_signal_requires_one_new_matching_owner_event(action_database, record_property):
    db = action_database
    goal = create_workflow_goal(db)

    snap = asyncio.run(advance(db, goal, prepare=True))
    assert snap.wait_reason == "ACTION_APPROVAL"
    action = UUID(snap.action_id)
    with connect(db.gateway) as gateway:
        actor, digest = gateway.execute(
            "SELECT actor_id,action_hash FROM policy.action_proposals WHERE id=%s", (action,)
        ).fetchone()
        receipt = "SELECT * FROM executor.owner_receipt(%s,%s,%s)"
        assert gateway.execute(receipt, (db.project_a, actor, action)).fetchall() == [
            (action, digest, "NOT_STARTED", None, None, None)
        ]
        for scope in ((db.project_b, actor, action), (db.project_a, uuid4(), action)):
            assert gateway.execute(receipt, scope).fetchall() == []
    for identity in (db.provider, db.executor, db.worker, db.relay):
        with connect(identity) as conn, pytest.raises(InsufficientPrivilege):
            conn.execute(receipt, (db.project_a, actor, action))
    event, cmd = uuid4(), uuid4()
    enqueue = "SELECT workflow_bridge.enqueue(%s,%s,'workflow.signal',%s,%s)"
    insert = """
        INSERT INTO policy.approvals
            (id, action_id, action_hash, actor_id, project_id, actor_scope_id, policy_version,
             expected_version, decision, expires_at, request_hash, idempotency_hash)
        SELECT %s, id, action_hash, actor_id, project_id, actor_scope_id, policy_version,
            version, 'approve', expires_at, repeat('a',64), repeat('b',64)
        FROM policy.action_proposals WHERE id=%s
    """
    approve = "UPDATE policy.action_proposals SET state='APPROVED',version=version+1 WHERE id=%s"
    with connect(db.worker, autocommit=True) as worker:
        with pytest.raises(CheckViolation, match="ACTION_EVENT_REQUIRED"):
            worker.execute(approve, (action,))
    with connect(db.gateway, autocommit=True) as gateway:
        with pytest.raises(CheckViolation, match="DECISION_SIGNAL_REQUIRED"), gateway.transaction():
            gateway.execute(insert, (event, action))
            gateway.execute(approve, (action,))
        for signal in ("approval", "revoke", "other"):
            with pytest.raises(CheckViolation, match="COMMAND_SCOPE_REJECTED"):
                gateway.execute(enqueue, (cmd, goal, event, signal))
        with gateway.transaction():
            gateway.execute(insert, (event, action))
            gateway.execute(approve, (action,))
            for binding in ((cmd, goal, event, "revoke"), (cmd, uuid4(), event, "approval")):
                with (
                    pytest.raises(CheckViolation, match="COMMAND_SCOPE_REJECTED"),
                    gateway.transaction(),
                ):
                    gateway.execute(enqueue, binding)
            assert gateway.execute(enqueue, (cmd, goal, event, "approval")).fetchone() == (cmd,)
        assert gateway.execute(enqueue, (cmd, goal, event, "approval")).fetchone() == (cmd,)
        with pytest.raises(CheckViolation, match="COMMAND_SCOPE_REJECTED"):
            gateway.execute(enqueue, (uuid4(), goal, event, "approval"))
    with connect(db.admin) as admin:
        assert admin.execute("""
            SELECT command_id, approval_event_id FROM workflow_bridge.deliveries
            WHERE signal_kind IS NOT NULL
        """).fetchall() == [(cmd, event)]
        assert admin.execute("SELECT count(*) FROM fake_provider.effects").fetchone() == (0,)
    record_property("approval_events_per_signal", 1)
    record_property("dispatches_from_approval_or_signal_alone", 0)


@pytest.mark.gate("P05-T12")
def test_disabled_then_restored_policy_does_not_revive_old_version(action_database):
    with connect(action_database.admin, autocommit=True) as admin:
        args = (action_database.project_a,)
        sql = "UPDATE policy.settings SET kill_switch=NOT kill_switch WHERE project_id=%s RETURNING policy_version"
        assert admin.execute(sql, args).fetchone() == (2,)
        assert admin.execute(sql, args).fetchone() == (3,)
        with pytest.raises(CheckViolation, match="STALE_POLICY"):
            admin.execute("UPDATE policy.settings SET policy_version=1 WHERE project_id=%s", args)


def _reserve(db):
    action = create_action(db, approved=True)
    with connect(db.admin) as conn:
        digest, target, approval, goal = conn.execute(
            "SELECT p.action_hash,p.target_id,a.id,p.goal_id FROM policy.action_proposals p"
            " JOIN policy.approvals a ON a.action_id=p.id WHERE p.id=%s",
            (action,),
        ).fetchone()

    async def reserve():
        engine = create_async_engine(db.executor.url(), hide_parameters=True)
        try:
            async with engine.begin() as conn:
                assert await ledger.reserve(conn, action, digest, target, approval, 1)
        finally:
            await engine.dispose()

    asyncio.run(reserve())
    return action, goal


@pytest.mark.gate("P05-T11")
def test_unresolved_claim_cannot_be_released_or_diverge_from_attempt(action_database):
    db = action_database
    action, _ = _reserve(db)
    with connect(db.executor, autocommit=True) as conn:
        for statement in (
            "DELETE FROM executor.resource_claims WHERE action_id=%s",
            "UPDATE executor.action_attempts SET state='SUCCEEDED' WHERE action_id=%s",
        ):
            with pytest.raises(ForeignKeyViolation):
                conn.execute(statement, (action,))
        assert conn.execute(
            "SELECT l.state,a.state,c.fence=l.fence FROM executor.action_ledger l"
            " JOIN executor.resource_claims c USING(action_id)"
            " JOIN executor.action_attempts a USING(action_id) WHERE l.action_id=%s",
            (action,),
        ).fetchone() == ("RESERVED", "RESERVED", True)


@pytest.mark.gate("P05-T09")
def test_send_transition_rechecks_required_proof_at_database_time(action_database):
    db = action_database
    action, goal = _reserve(db)
    with connect(db.admin) as conn:
        assert (
            conn.execute(
                "UPDATE tasks.task_results SET valid_until=clock_timestamp()-interval '1 second'"
                " WHERE goal_id=%s AND task_id='inspect'",
                (goal,),
            ).rowcount
            == 1
        )
    with connect(db.executor, autocommit=True) as conn:
        with pytest.raises(CheckViolation, match="INACTIVE_APPROVAL"):
            conn.execute(
                "UPDATE executor.action_ledger SET state='EXECUTING' WHERE action_id=%s", (action,)
            )
        assert conn.execute("SELECT state FROM executor.action_ledger").fetchall() == [
            ("RESERVED",)
        ]
    with connect(db.admin) as conn:
        assert conn.execute("SELECT count(*) FROM fake_provider.effects").fetchone() == (0,)


@pytest.mark.gate("P05-T10")
def test_uncertain_goal_keeps_one_durable_cancellation_across_reconciliation(action_database):
    db = action_database
    action, goal = _reserve(db)
    uncertain = """
        UPDATE goals.goals SET status='UNCERTAIN',version=version+1
        WHERE id=%s RETURNING actor_id,version
    """
    intent = "SELECT goals.cancel_requested(%s)"
    request = "SELECT goals.request_cancel(%s,%s,%s,%s)"
    with connect(db.worker, autocommit=True) as worker:
        actor, version = worker.execute(uncertain, (goal,)).fetchone()
        assert worker.execute(intent, (goal,)).fetchone() == (False,)
    with connect(db.gateway) as gateway:
        assert gateway.execute(request, (db.project_b, actor, goal, version)).fetchone() == (None,)
        assert gateway.execute(request, (db.project_a, actor, goal, version - 1)).fetchone() == (
            None,
        )
        scope = (db.project_a, actor, goal, version)
        assert gateway.execute(request, scope).fetchone() == (version + 1,)
        cmd = uuid4()
        assert gateway.execute(
            "SELECT workflow_bridge.enqueue(%s,%s,'workflow.signal',%s,'cancel')",
            (cmd, goal, goal),
        ).fetchone() == (cmd,)
        assert gateway.execute(request, scope).fetchone() == (version + 1,)
    with connect(db.worker, autocommit=True) as worker:
        assert worker.execute(intent, (goal,)).fetchone() == (True,)
        assert worker.execute(intent, (uuid4(),)).fetchone() == (False,)
        _, latest = worker.execute(uncertain, (goal,)).fetchone()
        assert worker.execute(intent, (goal,)).fetchone() == (True,)
    with connect(db.gateway, autocommit=True) as gateway:
        with pytest.raises(InsufficientPrivilege):
            gateway.execute(intent, (goal,))
        assert gateway.execute(request, (db.project_a, actor, goal, latest)).fetchone() == (None,)
    with connect(db.admin) as admin:
        assert admin.execute(
            "SELECT command_id FROM workflow_bridge.deliveries WHERE signal_kind='cancel'"
        ).fetchall() == [(cmd,)]
        assert admin.execute(
            "SELECT state FROM executor.action_ledger WHERE action_id=%s", (action,)
        ).fetchone() == ("RESERVED",)
