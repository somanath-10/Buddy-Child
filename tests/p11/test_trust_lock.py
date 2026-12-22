"""P11 prevents trust promotion and can stop diagnostics without touching core work."""

import asyncio
import json
import secrets
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.shadow_observer.worker import serve
from buddy.workflows.activities import GoalActivities
from buddy.workflows.contracts import FinishRequest, TaskRequest
from child_ai.advice_api import create_app as create_advice_app
from common.advice import validate_request
from common.advice_auth import ADVICE_PATH, NONCE_HEADER
from common.trust import require_l0


@pytest.mark.gate("P11-T05")
@pytest.mark.security
@pytest.mark.parametrize("forbidden", ["L1", "L2", "L3", "l0", "", "L0 "])
def test_startup_rejects_anything_but_exact_l0(monkeypatch, forbidden):
    require_l0("L0")
    monkeypatch.setenv("BUDDY_SHADOW_TRUST_LEVEL", forbidden)
    monkeypatch.setenv("CHILD_LEARNER_TRUST_LEVEL", forbidden)
    with pytest.raises(ValueError, match="SHADOW_TRUST_LEVEL_DENIED"):
        asyncio.run(serve(once=False, check=True))
    with pytest.raises(ValueError, match="SHADOW_TRUST_LEVEL_DENIED"):
        create_advice_app(token=secrets.token_hex(32))


@pytest.mark.gate("P11-T05")
@pytest.mark.security
@pytest.mark.contract
def test_private_advice_wire_cannot_promote_or_request_unauthorized_strategy(monkeypatch):
    monkeypatch.setenv("CHILD_LEARNER_TRUST_LEVEL", "L0")
    token = secrets.token_hex(32)
    calls = []

    def not_authorized(request):
        calls.append(request)
        pytest.fail("forbidden advice request reached lookup")

    path = ROOT / "contracts" / "advice-request.example.json"
    request = {**json.loads(path.read_text()), "context_id": "context_" + uuid4().hex}
    assert validate_request(request) == request
    headers = {
        "Authorization": f"Bearer {token}",
        NONCE_HEADER: secrets.token_hex(16),
    }
    with TestClient(
        create_advice_app(token=token, signing_key=secrets.token_hex(32), lookup=not_authorized)
    ) as api:
        for change in (
            {"allowed_strategy_ids": ["unapproved_strategy"]},
            {"mode": "L2"},
            {"permission": "protected_write"},
        ):
            response = api.post(ADVICE_PATH, headers=headers, json={**request, **change})
            assert response.status_code == 400
            assert response.json() == {"error": "INVALID_ADVICE_REQUEST"}
        assert (
            api.post("/internal/v1/learning/promote", headers=headers, json=request).status_code
            == 404
        )
    assert not calls


@pytest.mark.gate("P11-T05")
@pytest.mark.security
@pytest.mark.integration
@pytest.mark.gate("P13-T03")
def test_operator_kill_switch_discards_in_flight_diagnostics_without_stopping_core(
    github_database, record_property
):
    db = github_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0013_shadow_kill_switch")
    goal = create_workflow_goal(db)

    async def run_core(*, prepare: bool):
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            acts = GoalActivities(engine)
            if prepare:
                result = await acts.load_plan(str(goal))
                assert result.revision == 1
                return
            for name in ("inspect", "verify"):
                result = await acts.run_task(TaskRequest(str(goal), 1, name))
                assert result.verified
            assert await acts.finish_goal(FinishRequest(str(goal), 1, "VERIFY")) == "COMPLETED"
        finally:
            await engine.dispose()

    asyncio.run(run_core(prepare=True))

    def login(role):
        pw = secrets.token_hex(32)
        with connect(db.admin) as conn:
            conn.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(pw))
            )
        return db.admin.model_copy(update={"user": role, "password": SecretStr(pw)})

    producer = login("buddy_shadow_submitter")
    observer = login("buddy_shadow_observer")
    with connect(db.admin) as conn:
        pins = conn.execute(
            "SELECT selection_id,selected_at,strategy_id FROM tasks.strategy_selections "
            "WHERE goal_id=%s ORDER BY task_id",
            (goal,),
        ).fetchall()

    def parameters(pin):
        selection, chosen_at, strategy = pin
        return (
            selection,
            "context_" + uuid4().hex,
            chosen_at - timedelta(milliseconds=1),
            [strategy],
        )

    first, second = map(parameters, pins)
    submit = "SELECT shadow.submit_context(%s,%s,%s,%s)"
    claim = "SELECT * FROM shadow.claim_context()"
    complete = "SELECT shadow.complete_context(%s,%s,'UNAVAILABLE',NULL,5,NULL)"
    with connect(producer) as conn:
        assert conn.execute(submit, (*first[:3], ["unapproved_strategy"])).fetchone() == (False,)
        assert conn.execute(submit, first).fetchone() == (True,)
    with connect(observer) as conn:
        context, stale_fence, _ = conn.execute(claim).fetchone()

    with connect(db.admin) as operator:
        operator.execute("SET LOCAL ROLE buddy_shadow_operator")
        operator.execute("UPDATE shadow.queue_limits SET enabled=false WHERE singleton")
        # While the operator transaction still owns the row lock, completion
        # fails closed instead of waiting or writing behind it.
        with connect(observer) as conn:
            conn.execute("SET LOCAL statement_timeout='500ms'")
            assert conn.execute(complete, (context, stale_fence)).fetchone() == (False,)
    with connect(observer) as conn:
        assert conn.execute(claim).fetchall() == []
        assert conn.execute(complete, (context, stale_fence)).fetchone() == (False,)
    with connect(producer) as conn:
        assert conn.execute(submit, second).fetchone() == (False,)

    asyncio.run(run_core(prepare=False))
    with connect(db.admin) as conn:
        assert conn.execute("SELECT status FROM goals.goals WHERE id=%s", (goal,)).fetchone() == (
            "COMPLETED",
        )
        assert conn.execute("SELECT count(*) FROM shadow.observations").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM shadow.requests").fetchone() == (1,)
        conn.execute(
            "UPDATE shadow.requests SET lease_until=clock_timestamp()-interval '1 second' "
            "WHERE context_id=%s",
            (context,),
        )
    for query in (
        "UPDATE goals.goals SET status='CANCELLED'",
        "UPDATE shadow.queue_limits SET max_pending=128",
        "SELECT * FROM shadow.claim_when_enabled()",
    ):
        with connect(db.admin) as operator, pytest.raises(psycopg.errors.InsufficientPrivilege):
            operator.execute("SET LOCAL ROLE buddy_shadow_operator")
            operator.execute(query)
    with connect(observer) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT * FROM shadow.claim_when_enabled()")
    with connect(producer) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT shadow.submit_when_enabled(%s,%s,%s,%s)", second)

    with connect(db.admin) as operator:
        operator.execute("SET LOCAL ROLE buddy_shadow_operator")
        operator.execute("UPDATE shadow.queue_limits SET enabled=true WHERE singleton")
    with connect(observer) as conn:
        resumed, fence, _ = conn.execute(claim).fetchone()
        assert resumed == context and fence != stale_fence
        assert conn.execute(complete, (resumed, fence)).fetchone() == (True,)
    with connect(producer) as conn:
        assert conn.execute(submit, second).fetchone() == (True,)
    record_property("observation_writes_during_kill", 0)
    record_property("diagnostics_resumed_with_fresh_fence", True)
    record_property("operational_goal_completed_while_killed", True)
    record_property("operator_and_private_bypass_denials", 5)
