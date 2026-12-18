"""Benign outage/retry contracts for the trusted local model budget boundary."""

import asyncio
from contextlib import asynccontextmanager, suppress
from uuid import uuid4

import pytest
from conftest import connect
from p02.test_model_gateway import Provider, arguments
from psycopg import sql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.model_gateway.ports import Completion
from buddy.model_gateway.service import MAX_OUTPUT, GatewayError, ModelGateway

pytestmark = [pytest.mark.integration, pytest.mark.chaos, pytest.mark.gate("P13-T03")]

_WORDS = "Synthetic owner request; no external services."
_RESERVATION = len(_WORDS.encode()) + MAX_OUTPUT  # Primary fixture rate is exactly one.
_OK = {"result": "ok"}


@asynccontextmanager
async def _gateway_database(db):
    engine = create_async_engine(db.gateway.url(), hide_parameters=True)
    try:
        yield engine
    finally:
        await engine.dispose()


def _usage(db, scope):
    with connect(db.admin) as admin:
        return admin.execute(
            """
            SELECT id,profile_id,result,reserved_minor,settled_minor,input_tokens,output_tokens
            FROM model_gateway.model_usage WHERE project_id=%s AND scope_id=%s
            ORDER BY created_at,id
            """,
            (db.project_a, scope),
        ).fetchall()


def test_cancelled_model_call_releases_capacity_without_refunding_unknown_cost(
    github_database, record_property
):
    db = github_database
    cancelled_scope, unrelated_scope = uuid4(), uuid4()

    async def scenario():
        async with _gateway_database(db) as engine:
            held = Provider(hold=asyncio.Event())
            secondary = Provider()
            before = ModelGateway(
                engine,
                providers={"fake-a": held, "fake-b": secondary},
                budget_minor=_RESERVATION,
                concurrency=1,
                timeout=4,
            )
            args = arguments(db.project_a, scope_id=cancelled_scope, owner_text=_WORDS)
            other = arguments(db.project_a, scope_id=unrelated_scope, owner_text=_WORDS)
            request = asyncio.create_task(before.generate(**args))
            try:
                await asyncio.wait_for(held.entered.wait(), 3)
                assert _usage(db, cancelled_scope)[0][2] == "pending"
                with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED"):
                    await before.generate(**other)
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request
            finally:
                held.hold.set()
                if not request.done():
                    request.cancel()
                    with suppress(asyncio.CancelledError):
                        await request

            assert [row[1:] for row in _usage(db, cancelled_scope)] == [
                ("fake-a", "cancelled", _RESERVATION, None, None, None)
            ]
            assert len(held.calls) == 1 and not secondary.calls
            assert _usage(db, unrelated_scope) == []

            recovered = Provider()
            after = ModelGateway(
                engine,
                providers={"fake-a": recovered, "fake-b": secondary},
                budget_minor=_RESERVATION,
                concurrency=1,
            )
            with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED"):
                await after.generate(**args)
            assert not recovered.calls and not secondary.calls
            assert await after.generate(**other) == _OK
            assert len(recovered.calls) == 1
            assert [row[1:] for row in _usage(db, unrelated_scope)] == [
                ("fake-a", "ok", _RESERVATION, 20, 12, 8)
            ]

    asyncio.run(scenario())
    record_property("unknown_charge_reservation_retained", _RESERVATION)
    record_property("cancel_freed_global_slot_for_unrelated_scope", True)
    record_property("additional_calls_on_cancelled_scope", 0)


def test_timeout_never_uses_equivalent_fallback_if_unknown_bill_exhausts_the_scope(
    github_database, record_property
):
    db, scope = github_database, uuid4()

    async def scenario():
        async with _gateway_database(db) as engine:
            held = Provider(hold=asyncio.Event())
            fallback = Provider()
            # This could pay for the secondary alone, but not that secondary
            # plus a primary request whose billed usage is still unknown.
            broker = ModelGateway(
                engine,
                providers={"fake-a": held, "fake-b": fallback},
                budget_minor=2 * _RESERVATION,
                concurrency=1,
                timeout=0.18,
            )
            with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED"):
                await broker.generate(**arguments(db.project_a, scope_id=scope, owner_text=_WORDS))
            assert len(held.calls) == 1 and not fallback.calls
            assert [row[1:] for row in _usage(db, scope)] == [
                ("fake-a", "timeout", _RESERVATION, None, None, None)
            ]

    asyncio.run(scenario())
    record_property("timed_out_local_model_calls", 1)
    record_property("fallback_calls_with_unconfirmed_bill_over_cap", 0)


def test_rolled_back_settlement_reclaims_capacity_without_replaying_or_refunding(
    github_database, record_property
):
    db, scope = github_database, uuid4()
    with connect(db.admin) as admin:
        admin.execute(
            sql.SQL("""
                CREATE FUNCTION model_gateway.test_benign_settlement_retry()
                RETURNS trigger LANGUAGE plpgsql AS $fixture$
                BEGIN
                    IF NEW.scope_id = {}::uuid AND NEW.result='ok' THEN
                        RAISE EXCEPTION 'synthetic transient settlement fault' USING ERRCODE='40001';
                    END IF;
                    RETURN NEW;
                END $fixture$;
                CREATE TRIGGER test_benign_settlement_retry
                BEFORE UPDATE OF result ON model_gateway.model_usage
                FOR EACH ROW EXECUTE FUNCTION model_gateway.test_benign_settlement_retry()
            """).format(sql.Literal(scope))
        )
    args = arguments(db.project_a, scope_id=scope, owner_text=_WORDS)
    independent_scope = arguments(db.project_a, owner_text=_WORDS)
    fake = Provider()

    async def lost_settlement():
        async with _gateway_database(db) as engine:
            broker = ModelGateway(
                engine, providers={"fake-a": fake}, concurrency=1, budget_minor=_RESERVATION
            )
            with pytest.raises(DBAPIError) as denied:
                await broker.generate(**args)
            assert denied.value.orig.sqlstate == "40001"

    try:
        asyncio.run(lost_settlement())
    finally:
        with connect(db.admin) as admin:
            admin.execute("DROP TRIGGER test_benign_settlement_retry ON model_gateway.model_usage")
            admin.execute("DROP FUNCTION model_gateway.test_benign_settlement_retry()")

    [(reservation, *state)] = _usage(db, scope)
    assert state == ["fake-a", "pending", _RESERVATION, None, None, None]
    assert len(fake.calls) == 1

    async def reconcile_on_admission():
        async with _gateway_database(db) as engine:
            new_fake = Provider()
            restarted = ModelGateway(
                engine,
                providers={"fake-a": new_fake},
                concurrency=1,
                budget_minor=_RESERVATION,
            )
            with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED"):
                await restarted.generate(**args)
            with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED"):
                await restarted.generate(**independent_scope)
            assert not new_fake.calls

            _age_reservation(db, scope)
            with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED"):
                await restarted.generate(**args)
            assert _usage(db, scope)[0][2] == "usage_unknown"
            assert not new_fake.calls
            assert await restarted.generate(**independent_scope) == _OK
            assert len(new_fake.calls) == 1

    asyncio.run(reconcile_on_admission())
    assert _usage(db, scope) == [
        (reservation, "fake-a", "usage_unknown", _RESERVATION, None, None, None)
    ]
    record_property("provider_result_not_replayed_after_storage_rollback", True)
    record_property("trusted_reconciliation_preserved_unknown_charge", _RESERVATION)


def _age_reservation(db, scope):
    # Age only the isolated fixture row rather than sleeping for the real safety window.
    with connect(db.admin) as admin:
        updated = admin.execute(
            """
            UPDATE model_gateway.model_usage
                SET created_at = statement_timestamp() - interval '3 minutes'
            WHERE project_id=%s AND scope_id=%s AND result='pending'
            """,
            (db.project_a, scope),
        )
        assert updated.rowcount == 1


@pytest.mark.parametrize("reclaimed", [False, True], ids=["expired", "already_reclaimed"])
def test_expired_reservation_cannot_return_late_provider_output(github_database, reclaimed):
    db, scope = github_database, uuid4()

    async def scenario():
        async with _gateway_database(db) as engine:
            old = Provider(hold=asyncio.Event())
            new = Provider()
            before = ModelGateway(engine, providers={"fake-a": old}, concurrency=1, timeout=5)
            after = ModelGateway(engine, providers={"fake-a": new}, concurrency=1)
            request = asyncio.create_task(
                before.generate(**arguments(db.project_a, scope_id=scope, owner_text=_WORDS))
            )
            try:
                await asyncio.wait_for(old.entered.wait(), 3)
                _age_reservation(db, scope)
                if reclaimed:
                    assert await after.generate(**arguments(db.project_a)) == _OK
                old.hold.set()
                with pytest.raises(GatewayError, match="MODEL_RESERVATION_EXPIRED"):
                    await request
                if not reclaimed:
                    assert _usage(db, scope)[0][2] == "pending"
                    assert await after.generate(**arguments(db.project_a)) == _OK
                assert len(old.calls) == len(new.calls) == 1
                assert [row[1:] for row in _usage(db, scope)] == [
                    ("fake-a", "usage_unknown", _RESERVATION, None, None, None)
                ]
            finally:
                old.hold.set()
                if not request.done():
                    request.cancel()
                    with suppress(asyncio.CancelledError):
                        await request

    asyncio.run(scenario())


def test_model_does_not_dispatch_after_budget_admission_outlives_deadline(
    github_database, monkeypatch
):
    db, scope = github_database, uuid4()

    async def scenario():
        async with _gateway_database(db) as engine:
            fake = Provider()
            gateway = ModelGateway(engine, providers={"fake-a": fake}, timeout=0.1)
            reserve = gateway.ledger.reserve

            async def slow_admission(*args, **kwargs):
                reservation = await reserve(*args, **kwargs)
                await asyncio.sleep(0.25)
                return reservation

            monkeypatch.setattr(gateway.ledger, "reserve", slow_admission)
            with pytest.raises(GatewayError, match="MODEL_TIMEOUT"):
                await gateway.generate(**arguments(db.project_a, scope_id=scope, owner_text=_WORDS))
            assert not fake.calls
            assert [row[1:] for row in _usage(db, scope)] == [
                ("fake-a", "timeout", _RESERVATION, 0, None, None)
            ]

    asyncio.run(scenario())


def test_model_rejects_late_output_when_adapter_suppresses_cancellation(github_database):
    db, scope = github_database, uuid4()

    class LateOnCancel(Provider):
        async def complete(self, request):
            try:
                return await super().complete(request)
            except asyncio.CancelledError:
                return Completion(self.raw, 12, 8)

    async def scenario():
        async with _gateway_database(db) as engine:
            fake = LateOnCancel(hold=asyncio.Event())
            gateway = ModelGateway(engine, providers={"fake-a": fake}, timeout=0.1)
            with pytest.raises(GatewayError, match="MODEL_TIMEOUT"):
                await gateway.generate(
                    **arguments(db.project_a, scope_id=scope, owner_text=_WORDS, policy="private")
                )
            assert len(fake.calls) == 1
            assert [row[1:] for row in _usage(db, scope)] == [
                ("fake-a", "timeout", _RESERVATION, None, None, None)
            ]

    asyncio.run(scenario())
