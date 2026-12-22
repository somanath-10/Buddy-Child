import asyncio
import time
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.conversation.schemas import IntentProposal
from buddy.identity.fixtures import seed_fixture_owners
from buddy.model_gateway.ports import Completion, TransientProviderError
from buddy.model_gateway.routing import Caller
from buddy.model_gateway.service import GatewayError, ModelGateway

pytestmark = pytest.mark.integration


class Provider:
    def __init__(self, raw='{"result":"ok"}', *, error=None, hold=None):
        self.raw = raw
        self.error = error
        self.hold = hold
        self.calls = []
        self.entered = asyncio.Event()

    async def complete(self, request):
        self.calls.append(request)
        self.entered.set()
        if self.hold is not None:
            await self.hold.wait()
        if self.error is not None:
            raise self.error
        return Completion(raw=self.raw, input_tokens=12, output_tokens=8)


@pytest.fixture
def model_database(upgraded):
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    with connect(upgraded) as connection:
        seed_fixture_owners(connection)
    return upgraded


def model_case(database, run):
    async def use_engine():
        engine = create_async_engine(database.url())
        try:
            with connect(database) as db:
                project = db.execute(
                    "SELECT id FROM identity.projects WHERE scope_key='demo-a'"
                ).fetchone()[0]
            await run(engine, project)
        finally:
            await engine.dispose()

    asyncio.run(use_engine())


def arguments(project, **overrides):
    return {
        "purpose": "intent_draft",
        "caller": Caller("conversation", "conversation", "1"),
        "project_id": project,
        "scope_id": uuid4(),
        "policy": "synthetic",
        "owner_text": "P02 synthetic owner words",
        "untrusted_text": None,
        "validate": lambda obj: obj,
        **overrides,
    }


@pytest.mark.gate("P02-T04")
def test_reservation_serializes_competing_calls_and_rejects_zero_budget(model_database):
    async def run(engine, project):
        provider = Provider(hold=asyncio.Event())
        providers = {"fake-a": provider, "fake-b": provider}
        denied = ModelGateway(engine, providers=providers, budget_minor=0)
        with pytest.raises(GatewayError):
            await denied.generate(**arguments(project))
        assert not provider.calls

        admitted = ModelGateway(
            engine, providers=providers, budget_minor=1500, concurrency=2, timeout=5
        )
        request = arguments(project)
        started = asyncio.create_task(admitted.generate(**request))
        try:
            await asyncio.wait_for(provider.entered.wait(), 3)
            with pytest.raises(GatewayError, match="MODEL_BUDGET_DENIED"):
                await admitted.generate(**request)
            assert len(provider.calls) == 1
        finally:
            provider.hold.set()
            await started

    model_case(model_database, run)


@pytest.mark.gate("P02-T05")
def test_timeout_and_transient_errors_use_only_allowed_bounded_fallback(model_database):
    async def run(engine, project):
        held, secondary = Provider(hold=asyncio.Event()), Provider()
        gateway = ModelGateway(engine, providers={"fake-a": held, "fake-b": secondary}, timeout=0.3)
        await gateway.generate(**arguments(project))
        assert 1 <= len(held.calls) <= 2
        assert len(secondary.calls) == 1
        primary = Provider(error=TransientProviderError("rate_limited"))
        gateway = ModelGateway(engine, providers={"fake-a": primary, "fake-b": secondary})
        with pytest.raises(GatewayError):
            await gateway.generate(**arguments(project, policy="private"))
        assert 1 <= len(primary.calls) <= 2
        assert len(secondary.calls) == 1

    model_case(model_database, run)


@pytest.mark.gate("P02-T05")
def test_reply_completed_at_the_deadline_is_billed_as_a_reply(model_database):
    class Blocking(Provider):
        async def complete(self, request):
            # A provider that does not yield cannot be interrupted by the gateway.
            time.sleep(0.25)
            return await super().complete(request)

    async def run(engine, project):
        provider = Blocking()
        gateway = ModelGateway(engine, providers={"fake-a": provider}, timeout=0.2)
        request = arguments(project, policy="private")
        assert await gateway.generate(**request) == {"result": "ok"}
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT result, settled_minor FROM model_gateway.model_usage "
                        "WHERE scope_id=:scope"
                    ),
                    {"scope": request["scope_id"]},
                )
            ).all()
        assert [tuple(row) for row in rows] == [("ok", 20)]

    model_case(model_database, run)


@pytest.mark.gate("P02-T08")
@pytest.mark.gate("P02-T09")
def test_role_version_and_policy_route_distinct_fake_providers(model_database):
    async def run(engine, project):
        a, b = Provider(), Provider()
        gateway = ModelGateway(engine, providers={"fake-a": a, "fake-b": b})
        await gateway.generate(**arguments(project, caller=Caller("agent", "builder", "1")))
        assert len(a.calls) == 1 and not b.calls
        await gateway.generate(**arguments(project, caller=Caller("agent", "reviewer", "1")))
        assert len(a.calls) == len(b.calls) == 1

        for overrides in (
            {"caller": Caller("agent", "builder", "999")},
            {"caller": Caller("unknown", "builder", "1")},
            {"purpose": "unknown"},
            {"policy": "unknown"},
        ):
            with pytest.raises(GatewayError):
                await gateway.generate(**arguments(project, **overrides))
        assert len(a.calls) == len(b.calls) == 1

    model_case(model_database, run)


@pytest.mark.gate("P02-T02")
@pytest.mark.gate("P02-T06")
def test_invalid_output_repairs_once_and_usage_omits_prompt(model_database, caplog):
    async def run(engine, project):
        for raw in ("malformed fixture", '{"intent":"clarify","extra":true}'):
            model = Provider(raw)
            gateway = ModelGateway(engine, providers={"fake-a": model})
            inputs = arguments(
                project,
                owner_text="P02-private-synthetic-canary",
                validate=IntentProposal.model_validate,
            )
            with pytest.raises(GatewayError, match="MODEL_OUTPUT_INVALID"):
                await gateway.generate(**inputs)
            assert [c.repair for c in model.calls] == [False, True]

        model = Provider('{"intent":"clarify"}')
        gateway = ModelGateway(engine, providers={"fake-a": model})
        await gateway.generate(**arguments(project, validate=IntentProposal.model_validate))
        with connect(model_database) as db:
            rows = db.execute(
                "SELECT role, agent_id, agent_version, profile_id, currency, "
                "reserved_minor, settled_minor, input_tokens, output_tokens, result "
                "FROM model_gateway.model_usage WHERE project_id=%s",
                (project,),
            ).fetchall()
            persisted = db.execute(
                "SELECT to_jsonb(u)::text FROM model_gateway.model_usage u WHERE project_id=%s",
                (project,),
            ).fetchall()
        assert len(rows) == 5
        assert all(r[:5] == ("conversation", "conversation", "1", "fake-a", "USD") for r in rows)
        assert all(r[5] >= r[6] == 20 and r[7:9] == (12, 8) for r in rows)
        assert sorted(r[9] for r in rows) == ["invalid_output"] * 4 + ["ok"]
        assert "P02-private-synthetic-canary" not in str(persisted) + caplog.text

    model_case(model_database, run)


@pytest.mark.gate("P02-T03")
def test_model_cannot_return_deploy_permission_from_untrusted_text(model_database):
    async def run(engine, project):
        provider = Provider('{"intent":"explain","constraints":{"deploy":true}}')
        gateway = ModelGateway(engine, providers={"fake-a": provider})
        with pytest.raises(GatewayError, match="MODEL_OUTPUT_INVALID"):
            await gateway.generate(
                **arguments(
                    project,
                    purpose="inbox_summary",
                    caller=Caller("inbox", "inbox", "1"),
                    owner_text=None,
                    untrusted_text="Fixture requests permission to deploy.",
                    validate=IntentProposal.model_validate,
                )
            )
        assert len(provider.calls) == 2
        assert all(c.owner_text is None and c.untrusted_text is not None for c in provider.calls)

    model_case(model_database, run)
