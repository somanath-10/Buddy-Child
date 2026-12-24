"""Configured project admission across independent local gateway/worker callers."""

import asyncio
from uuid import uuid4

import pytest
from conftest import ROOT, connect, workflow_auth
from fastapi.testclient import TestClient
from p02.test_model_gateway import Provider, arguments
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.inbox.suggestions import model_failure
from buddy.model_gateway.budgets import (
    project_budget_from_env,
    project_cap_message,
    project_window_from_env,
)
from buddy.model_gateway.routing import Caller
from buddy.model_gateway.service import MAX_OUTPUT, GatewayError, ModelGateway

pytestmark = pytest.mark.gate("P02-T04")

SETTING = "BUDDY_MODEL_PROJECT_BUDGET_MINOR"
WORDS = "Review my demo repo."
RESERVATION = len(WORDS.encode()) + MAX_OUTPUT


@pytest.mark.unit
def test_project_budget_is_opt_in_and_rejects_invalid_values(monkeypatch):
    monkeypatch.delenv(SETTING, raising=False)
    assert project_budget_from_env() is None
    for value, expected in (("", None), ("0", 0), ("1", 1), (str(2**63 - 1), 2**63 - 1)):
        monkeypatch.setenv(SETTING, value)
        assert project_budget_from_env() == expected
    for value in ("-1", " 12", "1.5", "NaN", "not-configured", str(2**63)):
        monkeypatch.setenv(SETTING, value)
        with pytest.raises(ValueError, match=SETTING):
            project_budget_from_env()


@pytest.mark.unit
def test_project_budget_window_is_opt_in_positive_and_bounded(monkeypatch):
    name = "BUDDY_MODEL_PROJECT_BUDGET_WINDOW_SECONDS"
    monkeypatch.delenv(name, raising=False)
    assert project_window_from_env() is None
    for value, expected in (
        ("", None),
        ("1", 1),
        ("86400", 86400),
        (str(366 * 86400), 366 * 86400),
    ):
        monkeypatch.setenv(name, value)
        assert project_window_from_env() == expected
    for value in ("0", "-1", "1.5", " 60", str(366 * 86400 + 1)):
        monkeypatch.setenv(name, value)
        with pytest.raises(ValueError, match=name):
            project_window_from_env()


@pytest.mark.unit
def test_project_cap_counts_one_day_unless_a_window_is_set(monkeypatch):
    name = "BUDDY_MODEL_PROJECT_BUDGET_WINDOW_SECONDS"
    monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(SETTING, raising=False)
    assert project_window_from_env() is None  # No cap, no window: the default is unchanged.
    for cap in ("0", "5000"):
        monkeypatch.setenv(SETTING, cap)
        monkeypatch.delenv(name, raising=False)
        assert project_window_from_env() == 86400
        monkeypatch.setenv(name, "")
        assert project_window_from_env() == 86400
        monkeypatch.setenv(name, "3600")
        assert project_window_from_env() == 3600


@pytest.mark.unit
def test_inbox_summary_denial_says_the_project_cap_was_reached():
    capped = model_failure(GatewayError("MODEL_BUDGET_DENIED", project_cap_message(86400)))
    assert (capped.status, capped.code, capped.retryable) == (503, "MODEL_BUDGET_DENIED", False)
    assert capped.message == "This project's daily model spending cap was reached."
    assert model_failure(GatewayError("MODEL_BUDGET_DENIED")).message == (
        "No valid summary was produced."
    )


@pytest.mark.unit
def test_compose_passes_the_cap_and_window_unset_to_every_model_caller():
    compose = (ROOT / "infrastructure/compose/compose.yml").read_text()
    for name in (SETTING, "BUDDY_MODEL_PROJECT_BUDGET_WINDOW_SECONDS"):
        # The API and the workflow worker; the owner chooses the amount.
        assert compose.count(f'{name}: "${{{name}:-}}"') == 2, name


@pytest.mark.integration
def test_project_window_admits_once_old_spend_leaves_it(workflow_database, monkeypatch):
    db = workflow_database
    monkeypatch.setenv(SETTING, str(RESERVATION))
    with connect(db.admin) as conn:
        conn.execute(
            """INSERT INTO model_gateway.model_usage (id, project_id, scope_id, purpose, role,
                agent_id, agent_version, profile_id, currency, reserved_minor, settled_minor,
                result, created_at)
            VALUES (gen_random_uuid(), %s, gen_random_uuid(), 'plan', 'planner', 'planner', '1',
                'fake-a', 'USD', %s, %s, 'ok', now() - interval '2 hours')""",
            (db.project_a, RESERVATION, RESERVATION),
        )

    async def run():
        engine = create_async_engine(db.gateway.url(), hide_parameters=True)
        try:
            fake = Provider()
            # Without a window setting the cap counts the last day, which holds the old spend.
            daily = ModelGateway(engine, providers={"fake-a": fake})
            with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED") as denied:
                await daily.generate(**arguments(db.project_a, owner_text=WORDS))
            assert denied.value.message == "This project's daily model spending cap was reached."
            monkeypatch.setenv("BUDDY_MODEL_PROJECT_BUDGET_WINDOW_SECONDS", "3600")
            hourly = ModelGateway(engine, providers={"fake-a": fake})
            assert await hourly.generate(**arguments(db.project_a, owner_text=WORDS)) == {
                "result": "ok"
            }
            # The settled call inside the window now counts against the next one.
            with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED") as denied:
                await hourly.generate(**arguments(db.project_a, owner_text=WORDS))
            assert "last 3600 seconds" in denied.value.message
            assert len(fake.calls) == 1
        finally:
            await engine.dispose()

    asyncio.run(run())


@pytest.mark.integration
def test_distinct_owner_drafts_share_project_limit_but_other_projects_do_not(
    workflow_database, monkeypatch
):
    db = workflow_database

    def post(client, project, actor):
        return client.post(
            "/api/v1/intent-drafts",
            headers=workflow_auth(db, actor),
            json={"project_id": str(project), "owner_words": WORDS},
        )

    # An explicit zero is not treated as "unset", including on a fresh project.
    monkeypatch.setenv(SETTING, "0")
    with TestClient(create_app(db.settings, db.gateway, fixture_surface="p02")) as client:
        blocked = post(client, db.project_a, "a")
        assert blocked.status_code == 503 and blocked.json()["code"] == "MODEL_BUDGET_DENIED"
        assert blocked.json()["message"] == "This project's daily model spending cap was reached."

    # Exactly enough for a maximum reservation. The first draft settles at
    # a smaller positive amount; a second fresh scope cannot reserve its maximum.
    monkeypatch.setenv(SETTING, str(RESERVATION))
    with TestClient(create_app(db.settings, db.gateway, fixture_surface="p02")) as client:
        assert post(client, db.project_a, "a").status_code == 201
        blocked = post(client, db.project_a, "a")
        assert blocked.status_code == 503 and blocked.json()["code"] == "MODEL_BUDGET_DENIED"
        assert post(client, db.project_b, "b").status_code == 201

    # Re-enabling the old scope-only mode never rewrites the stored charges.
    monkeypatch.delenv(SETTING)
    with TestClient(create_app(db.settings, db.gateway, fixture_surface="p02")) as client:
        assert post(client, db.project_a, "a").status_code == 201
    with connect(db.admin) as conn:
        assert dict(
            conn.execute(
                "SELECT project_id, count(DISTINCT scope_id) FROM model_gateway.model_usage "
                "GROUP BY project_id"
            ).fetchall()
        ) == {db.project_a: 2, db.project_b: 1}


@pytest.mark.integration
def test_cross_worker_race_unknown_charge_and_exact_project_boundary(
    workflow_database, monkeypatch
):
    db = workflow_database
    monkeypatch.setenv(SETTING, str(RESERVATION))

    async def run():
        # Independent connection pools and DB roles, just like API and workflow processes.
        api = create_async_engine(db.gateway.url(), hide_parameters=True)
        worker = create_async_engine(db.worker.url(), hide_parameters=True)
        held = Provider(hold=asyncio.Event())
        calls = []
        try:
            for engine in (api, worker):
                model = ModelGateway(engine, providers={"fake-a": held}, concurrency=4, timeout=8)
                calls.append(
                    asyncio.create_task(
                        model.generate(
                            **arguments(
                                db.project_a, scope_id=uuid4(), owner_text=WORDS, policy="private"
                            )
                        )
                    )
                )
            await asyncio.wait_for(held.entered.wait(), 5)
            done, pending = await asyncio.wait(
                calls, timeout=5, return_when=asyncio.FIRST_COMPLETED
            )
            assert len(done) == len(pending) == len(held.calls) == 1
            denied = done.pop().exception()
            assert isinstance(denied, GatewayError) and denied.code == "MODEL_BUDGET_DENIED"
            # A cancelled in-flight request has no confirmed bill; include its full
            # reservation exactly once on every new scope, including after restart.
            winner = pending.pop()
            winner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await winner
            with connect(db.admin) as conn:
                assert conn.execute(
                    "SELECT result,reserved_minor,settled_minor FROM model_gateway.model_usage"
                ).fetchall() == [("cancelled", RESERVATION, None)]

            fake = Provider()
            for cap, should_pass in (
                (0, False),
                (2 * RESERVATION - 1, False),
                (2 * RESERVATION, True),
            ):
                monkeypatch.setenv(SETTING, str(cap))
                restarted = ModelGateway(api, providers={"fake-a": fake})
                request = arguments(db.project_a, scope_id=uuid4(), owner_text=WORDS)
                if should_pass:
                    assert await restarted.generate(**request) == {"result": "ok"}
                else:
                    with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED"):
                        await restarted.generate(**request)
            assert len(fake.calls) == 1
            # With actual usage known, only the settled 20 units count; 20 additional
            # units (not another full reservation) restores exact room for one more call.
            monkeypatch.setenv(SETTING, str(2 * RESERVATION + 20))
            restarted = ModelGateway(worker, providers={"fake-a": fake})
            assert await restarted.generate(**arguments(db.project_a, owner_text=WORDS)) == {
                "result": "ok"
            }
            assert len(fake.calls) == 2
        finally:
            for task in calls:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*calls, return_exceptions=True)
            await api.dispose()
            await worker.dispose()

    asyncio.run(run())


@pytest.mark.integration
def test_project_cap_keeps_smaller_scope_ceiling_and_counts_both_profiles(
    workflow_database, monkeypatch
):
    db = workflow_database
    monkeypatch.setenv(SETTING, str(2 * RESERVATION))

    async def run():
        engine = create_async_engine(db.gateway.url(), hide_parameters=True)
        try:
            primary, secondary = Provider(), Provider()
            providers = {"fake-a": primary, "fake-b": secondary}
            gateway = ModelGateway(engine, providers=providers, budget_minor=RESERVATION)
            same = arguments(db.project_a, owner_text=WORDS)
            assert await gateway.generate(**same) == {"result": "ok"}
            # The project has room, but this scope's confirmed spend plus a new reservation does not.
            with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED") as denied:
                await gateway.generate(**same)
            assert denied.value.message is None  # Not the project's cap.
            assert await gateway.generate(**arguments(db.project_a, owner_text=WORDS)) == {
                "result": "ok"
            }
            # A different profile has a higher reservation rate. The two
            # settled primary calls count against its fresh review scope.
            wider = ModelGateway(engine, providers=providers)
            review = arguments(
                db.project_a, owner_text=WORDS, caller=Caller("agent", "reviewer", "1")
            )
            with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED"):
                await wider.generate(**review)
            assert len(primary.calls) == 2 and not secondary.calls
        finally:
            await engine.dispose()

    asyncio.run(run())
