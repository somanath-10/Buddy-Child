"""An owner can free a stuck target. That never proves, repeats or approves an effect."""

from typing import get_args
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from fastapi.testclient import TestClient
from p05_support import create_action, scoped
from security.test_executor_concurrency import effects, rows, run
from security.test_late_reconciliation import Reader, quarantine

from buddy.audit.repository import AuditEvent
from buddy.gateway.app import create_app
from executor import late
from executor.late import LateReconciler
from integrations.provider_types import ReadUnavailable

pytestmark = [pytest.mark.security, pytest.mark.integration, pytest.mark.gate("P05-T05")]
STATE = "SELECT state,released_by IS NOT NULL FROM executor.action_ledger WHERE action_id=%s"


@pytest.fixture
def database(action_database):
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    return action_database


def end_goal(db, action):
    with connect(db.admin) as conn:
        conn.execute(
            """UPDATE goals.goals SET status='REQUIRES_REVIEW',version=version+1 WHERE id=(
               SELECT goal_id FROM policy.action_proposals WHERE id=%s)""",
            (action,),
        )


def age(db, interval="2 hours"):
    with connect(db.admin) as conn:
        conn.execute("SET LOCAL session_replication_role=replica")
        conn.execute(
            "UPDATE executor.action_ledger SET updated_at=clock_timestamp()-%s::interval",
            (interval,),
        )


class Owner:
    def __init__(self, db, client, action):
        self.db, self.client, self.action = db, client, action
        self.path = f"/api/v1/actions/{action}/release"

    def status(self, owner="a"):
        return self.client.get(self.path, **scoped(self.db, owner))

    def body(self, **changes):
        view = self.client.get(f"/api/v1/actions/{self.action}", **scoped(self.db)).json()
        return {
            "schema_version": 2,
            "release_id": str(uuid4()),
            "action_id": str(self.action),
            "action_hash": view["action_hash"],
            "project_id": view["action"]["project_id"],
            "actor_scope_id": view["action"]["actor_scope_id"],
            "attempt_no": 1,
            "confirmation": "checked_target_manually",
        } | changes

    def send(self, body, key="release-1", owner="a"):
        options = scoped(self.db, owner)
        options["headers"]["Idempotency-Key"] = key
        return self.client.post(self.path, json=body, **options)


@pytest.fixture
def stuck(database):
    db = database
    action = create_action(db, approved=True)
    provider = Reader(db)
    run(db, provider, lambda service: quarantine(service, provider, action))
    with TestClient(create_app(db.settings, db.gateway)) as client:
        yield db, provider, Owner(db, client, action)


def poll(db, provider):
    run(db, provider, lambda service: LateReconciler(service).poll())


def test_release_frees_the_target_but_the_outcome_stays_unknown(stuck):
    db, provider, owner = stuck
    waiting = create_action(db, approved=True)
    assert owner.status().json()["state"] == "UNAVAILABLE"
    end_goal(db, owner.action)
    assert owner.status().json()["state"] == "WAITING"
    assert owner.send(owner.body()).status_code == 409
    age(db)
    assert owner.status().json()["state"] == "AVAILABLE"

    body = owner.body()
    sent = owner.send(body)
    assert sent.status_code == 202 and sent.json()["state"] == "AUTHORIZED"
    assert owner.send(body).json() == sent.json()
    assert owner.send(owner.body()).status_code == 409  # reused key
    assert owner.send(owner.body(), key="release-2").status_code == 409  # already pending
    assert rows(db, STATE, owner.action) == [("MANUAL_REVIEW", False)]

    poll(db, provider)
    poll(db, provider)
    assert rows(db, STATE, owner.action) == [("MANUAL_REVIEW", True)]
    assert rows(db, "SELECT 1 FROM executor.resource_claims") == []
    assert owner.status().json()["state"] == "RELEASED"
    assert owner.send(body).json()["state"] == "RELEASED"
    assert (
        owner.client.get(f"/api/v1/actions/{owner.action}/receipt", **scoped(db)).json()["state"]
        == "MANUAL_REVIEW"
    )
    assert rows(
        db,
        """SELECT event,count(*) FROM audit.audit_events
           WHERE event LIKE 'target_release%%' GROUP BY 1 ORDER BY 1""",
    ) == [("target_release_authorized", 1), ("target_released", 1)]
    assert rows(
        db,
        "SELECT value FROM observability.fleet() WHERE metric='buddy_monitor_action_unresolved'",
    ) == [(0.0,)]

    async def scenario(service):
        # The released action can never be sent again; the next goal can use the target.
        assert await service.execute(str(owner.action)) == "DENIED"
        assert await service.reconcile(str(owner.action)) == "DENIED"
        provider.answer = None
        assert await service.execute(str(waiting)) in {"SUCCEEDED", "UNKNOWN"}

    run(db, provider, scenario)
    assert len([args for args in provider.sends if args[0] == owner.action]) == 1
    assert len(provider.sends) == len(effects(db)) == 2


def test_release_waits_for_an_answer_but_not_forever(stuck):
    db, provider, owner = stuck
    end_goal(db, owner.action)
    age(db)
    assert owner.send(owner.body()).status_code == 202
    provider.answer = ReadUnavailable()
    poll(db, provider)
    assert rows(db, STATE, owner.action) == [("MANUAL_REVIEW", False)]
    with connect(db.admin) as conn:
        conn.execute(
            "UPDATE policy.target_releases SET created_at=clock_timestamp()-interval '31 minutes'"
        )
    poll(db, provider)
    assert rows(db, STATE, owner.action) == [("MANUAL_REVIEW", True)]


def test_effect_that_can_never_be_read_reaches_the_owner(database):
    db = database
    action = create_action(db, approved=True)
    provider = Reader(db)

    async def lose_reply(service):
        assert await service.execute(str(action)) == "UNKNOWN"
        provider.answer = ReadUnavailable()
        assert await service.reconcile(str(action)) == "UNKNOWN"

    run(db, provider, lose_reply)
    end_goal(db, action)
    age(db)
    poll(db, provider)
    assert rows(db, STATE, action) == [("UNKNOWN", False)]
    with connect(db.admin) as conn:
        conn.execute("SET LOCAL session_replication_role=replica")
        conn.execute("UPDATE executor.action_attempts SET started_at=now()-interval '2 hours'")
    age(db)
    poll(db, provider)
    assert rows(db, STATE, action) == [("MANUAL_REVIEW", False)]
    assert rows(db, "SELECT quarantined FROM executor.resource_claims") == [(True,)]
    age(db)
    with TestClient(create_app(db.settings, db.gateway)) as client:
        owner = Owner(db, client, action)
        assert owner.status().json()["state"] == "AVAILABLE"
    assert len(provider.sends) == 1


def test_one_failing_action_does_not_block_the_others(database, monkeypatch):
    db = database
    actions = sorted(create_action(db, owner, approved=True) for owner in ("a", "b"))
    provider = Reader(db)
    seen = []

    async def failing(executor, action):
        seen.append(action)
        raise ValueError("adapter text")

    async def scenario(service):
        for action in actions:
            assert await service.execute(str(action)) == "UNKNOWN"
            end_goal(db, action)
        age(db)
        monkeypatch.setattr(late, "recheck", failing)
        worker = LateReconciler(service)
        await worker.poll()
        await worker.poll()  # both are backing off now

    run(db, provider, scenario)
    assert seen == actions


def test_proof_wins_over_a_release(stuck):
    db, provider, owner = stuck
    end_goal(db, owner.action)
    age(db)
    assert owner.send(owner.body()).status_code == 202
    provider.answer = None
    poll(db, provider)
    assert rows(db, STATE, owner.action) == [("SUCCEEDED", False)]
    assert owner.status().json()["state"] == "UNAVAILABLE"


@pytest.mark.parametrize("change", ["expired", "revoked"])
def test_executor_revalidates_the_decision(stuck, change):
    db, provider, owner = stuck
    end_goal(db, owner.action)
    age(db)
    assert owner.send(owner.body()).status_code == 202
    with connect(db.admin) as conn:
        if change == "expired":
            conn.execute(
                "UPDATE policy.target_releases SET expires_at=clock_timestamp()-interval '1 second'"
            )
        else:
            conn.execute("UPDATE identity.memberships SET active=false")
    poll(db, provider)
    assert rows(db, STATE, owner.action) == [("MANUAL_REVIEW", False)]
    assert rows(db, "SELECT count(*) FROM executor.resource_claims") == [(1,)]


def test_release_is_exact_scoped_and_not_an_approval(stuck):
    db, _, owner = stuck
    end_goal(db, owner.action)
    age(db)
    assert owner.status("b").status_code == 404
    for changes, status in (
        ({"action_hash": "0" * 64}, 409),
        ({"attempt_no": 2}, 409),
        ({"action_id": str(uuid4())}, 409),
        ({"actor_scope_id": str(uuid4())}, 404),
        ({"confirmation": "yes"}, 422),
        ({"decision": "approve"}, 422),
    ):
        assert owner.send(owner.body(**changes), key=str(uuid4())).status_code == status, changes
    [(approval,)] = rows(db, "SELECT id FROM policy.approvals")
    assert owner.send(owner.body(release_id=str(approval)), key="reuse").status_code == 409
    assert rows(db, "SELECT count(*) FROM policy.target_releases") == [(0,)]


def test_no_role_can_release_without_a_live_decision(stuck):
    db, _, owner = stuck
    end_goal(db, owner.action)
    age(db)
    for role, statement in (
        (db.gateway, "SELECT * FROM policy.target_releases"),
        (db.gateway, "UPDATE executor.action_ledger SET released_by=gen_random_uuid()"),
        (db.executor, "INSERT INTO policy.target_releases(id) VALUES (gen_random_uuid())"),
        (
            db.executor,
            "SELECT policy.authorize_release(g,g,g,g,'x',1,'x','x') FROM gen_random_uuid() g",
        ),
        (db.worker, "UPDATE executor.action_ledger SET released_by=gen_random_uuid()"),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), connect(role) as conn:
            conn.execute(statement)
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="RELEASE_NOT_AUTHORIZED"),
        connect(db.executor) as conn,
    ):
        conn.execute("UPDATE executor.action_ledger SET released_by=gen_random_uuid()")
    # Dropping the claim alone still cannot commit.
    with pytest.raises(psycopg.errors.ForeignKeyViolation), connect(db.executor) as conn:
        conn.execute("DELETE FROM executor.resource_claims")


def test_newest_schema_accepts_every_audit_event_and_no_other(database):
    insert = "INSERT INTO audit.audit_events(trace_id,event,result) VALUES (%s,%s,'allowed')"
    with connect(database.admin) as conn:
        for name in get_args(AuditEvent.__value__):
            conn.execute(insert, (uuid4(), name))
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute(insert, (uuid4(), "unclassified"))
