"""Exercise the actual P03 -> P04 upgrade with synthetic data and isolated logins."""

from uuid import UUID, uuid4

import pytest
from conftest import connect, create_workflow_goal
from fastapi.testclient import TestClient
from psycopg.errors import CheckViolation, InsufficientPrivilege, UniqueViolation
from test_conversation_gate import draft, make_phase, response_ok
from test_goals_gate import commit, committed

from buddy.gateway.app import create_app

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P04-T06")]


def test_upgrade_preserves_unenrolled_goals_and_limits_writers(upgraded, request, record_property):
    phase = make_phase(upgraded, "0004_goals_planning")
    with TestClient(create_app(phase.settings, phase.gateway, fixture_surface="p03")) as api:
        draft_id = response_ok(draft(api, phase))["id"]
        old = UUID(committed(commit(api, phase, draft_id, str(uuid4()))))

    # Upgrade this same disposable database only after committing the historical goal.
    w = request.getfixturevalue("workflow_database")
    new = create_workflow_goal(w)
    with connect(w.admin) as db:
        actor = db.execute("SELECT actor_id FROM goals.goals WHERE id=%s", (new,)).fetchone()[0]
        [(command_id, goal)] = db.execute(
            "SELECT command_id, goal_id FROM workflow_bridge.deliveries"
        ).fetchall()
        assert goal == new

    with connect(w.gateway, autocommit=True) as db:
        for statement in (
            "SELECT * FROM workflow_bridge.command_outbox",
            "SELECT * FROM workflow_bridge.deliveries",
            "UPDATE goals.goals SET status='FAILED'",
            "INSERT INTO workflow_bridge.command_outbox DEFAULT VALUES",
            "INSERT INTO workflow_bridge.deliveries DEFAULT VALUES",
            "SELECT goals.workflow_run('00000000-0000-0000-0000-000000000000'::uuid)",
            "SELECT * FROM workflow_bridge.review_candidates(NULL,16)",
        ):
            with pytest.raises(InsufficientPrivilege):
                db.execute(statement)
        enqueue = "SELECT workflow_bridge.enqueue(%s,%s,'workflow.start',%s,NULL)"
        with pytest.raises(CheckViolation):
            db.execute(enqueue, (uuid4(), old, old))
        with pytest.raises(UniqueViolation):
            db.execute(enqueue, (command_id, new, old))
        assert db.execute(enqueue, (command_id, new, new)).fetchone() == (command_id,)
        cancel = "SELECT goals.request_cancel(%s,%s,%s,1)"
        assert db.execute(cancel, (w.project_a, actor, old)).fetchone() == (None,)
        assert db.execute(cancel, (w.project_b, actor, new)).fetchone() == (None,)
        with pytest.raises(CheckViolation):
            db.execute(
                "SELECT workflow_bridge.enqueue(%s,%s,'workflow.signal',%s,'answer')",
                (uuid4(), new, uuid4()),
            )

    with connect(w.worker, autocommit=True) as db:
        with pytest.raises(CheckViolation):
            db.execute("UPDATE goals.goals SET status='PLANNING' WHERE id=%s", (new,))
        # Enrollment precedes an ACK, but the run is not admitted until confirmed.
        assert db.execute("SELECT goals.workflow_run(%s)", (new,)).fetchone() == (None,)
        assert db.execute("SELECT id FROM goals.goals").fetchall() == [(new,)]
        assert (
            db.execute(
                "UPDATE goals.goals SET status='PLANNING',version=version+1 WHERE id=%s", (old,)
            ).rowcount
            == 0
        )
        for statement in (
            "SELECT * FROM workflow_bridge.command_outbox",
            "UPDATE goals.goals SET target='other'",
            "UPDATE tasks.task_results SET verified=true",
            "UPDATE owner_decisions.questions SET decision_digest=repeat('a',64)",
            "DELETE FROM audit.audit_events",
            "SELECT * FROM workflow_bridge.review_candidates(NULL,16)",
        ):
            with pytest.raises(InsufficientPrivilege):
                db.execute(statement)

    bound = str(uuid4())
    with connect(w.relay, autocommit=True) as db:
        assert db.execute("SELECT command_id FROM workflow_bridge.deliveries").fetchall() == [
            (command_id,)
        ]
        for statement in (
            "UPDATE workflow_bridge.deliveries SET goal_id=gen_random_uuid()",
            "SELECT * FROM goals.goals",
            "UPDATE workflow_bridge.command_outbox SET subject_ref=gen_random_uuid()",
            "SELECT * FROM owner_decisions.answers",
            "SELECT workflow_bridge.enqueue(NULL,NULL,NULL,NULL,NULL)",
            "SELECT goals.workflow_run('00000000-0000-0000-0000-000000000000'::uuid)",
        ):
            with pytest.raises(InsufficientPrivilege):
                db.execute(statement)

        with pytest.raises(CheckViolation):
            db.execute("UPDATE workflow_bridge.deliveries SET attempts=10")
        with pytest.raises(CheckViolation):
            db.execute("UPDATE workflow_bridge.deliveries SET run_id=%s", (bound,))
        assert (
            db.execute(
                "UPDATE workflow_bridge.deliveries SET run_id=%s,delivered_at=now()", (bound,)
            ).rowcount
            == 1
        )
        # The relay can consume the immutable pin but cannot change it.
        assert (
            db.execute("UPDATE workflow_bridge.deliveries SET run_id=%s", (str(uuid4()),)).rowcount
            == 0
        )
        assert db.execute(
            "SELECT * FROM workflow_bridge.review_candidates(NULL,16)"
        ).fetchall() == [(new, bound, command_id)]

    with connect(w.worker) as db:
        assert db.execute("SELECT goals.workflow_run(%s)", (new,)).fetchone() == (bound,)
    with connect(w.admin) as db:
        assert db.execute(
            "SELECT status, version FROM goals.goals WHERE id=%s", (old,)
        ).fetchone() == ("COMMITTED", 1)
        assert db.execute(
            "SELECT updated_at=created_at FROM goals.goals WHERE id=%s", (old,)
        ).fetchone() == (True,)
        assert db.execute("SELECT count(*) FROM workflow_bridge.command_outbox").fetchone() == (1,)
    record_property("historical_goal_worker_visible", False)
    record_property("verified_runtime_logins", "gateway, worker, relay")
