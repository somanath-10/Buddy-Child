"""Full capacity is retryable and is never confused with an exhausted budget."""

import asyncio
from uuid import uuid4

import pytest
from test_model_gateway import Provider, arguments, model_case, model_database

from buddy.conversation.schemas import DraftEdit, IntentProposal
from buddy.model_gateway.budgets import BudgetDenied, CapacityBusy
from buddy.model_gateway.ports import TransientProviderError
from buddy.model_gateway.routing import Caller, profiles
from buddy.model_gateway.service import GatewayError, ModelGateway

__all__ = ["model_database"]
pytestmark = pytest.mark.gate("P02-T04")
CALLER = Caller("conversation", "conversation", "1")


@pytest.mark.integration
def test_capacity_is_distinct_and_budget_denial_wins(model_database):
    async def run(engine, project):
        provider = Provider(hold=asyncio.Event())
        providers = {"fake-a": provider, "fake-b": provider}
        gateway = ModelGateway(engine, providers=providers, concurrency=1, timeout=5)
        first = asyncio.create_task(gateway.generate(**arguments(project)))
        try:
            await asyncio.wait_for(provider.entered.wait(), 3)
            with pytest.raises(GatewayError, match="^MODEL_CAPACITY_BUSY$"):
                await gateway.generate(**arguments(project))
            profile = profiles("intent_draft", CALLER, "synthetic")[0]
            args = (project, uuid4(), "intent_draft", CALLER, profile)
            with pytest.raises(CapacityBusy) as busy:
                await gateway.ledger.reserve(*args, 1)
            assert not isinstance(busy.value, BudgetDenied)
            with pytest.raises(BudgetDenied):
                await gateway.ledger.reserve(*args, gateway.ledger.budget_minor + 1)
            assert len(provider.calls) == 1
        finally:
            provider.hold.set()
            await first
        await gateway.generate(**arguments(project))

    model_case(model_database, run)


@pytest.mark.integration
def test_capacity_after_a_real_dispatch_keeps_the_dispatched_failure(model_database):
    async def run(engine, project):
        primary = Provider(error=TransientProviderError("rate_limited"))
        gateway = ModelGateway(engine, providers={"fake-a": primary, "fake-b": Provider()})
        reserve = gateway.ledger.reserve
        attempts = 0

        async def second_attempt_is_busy(*args):
            nonlocal attempts
            attempts += 1
            if attempts > 1:
                raise CapacityBusy
            return await reserve(*args)

        gateway.ledger.reserve = second_attempt_is_busy
        with pytest.raises(GatewayError, match="^MODEL_RATE_LIMITED$"):
            await gateway.generate(**arguments(project))
        assert attempts == 2 and len(primary.calls) == 1

    model_case(model_database, run)


@pytest.mark.unit
def test_draft_text_rejects_nul():
    for model, extra in ((IntentProposal, {}), (DraftEdit, {"expected_version": 1})):
        for field in ("criteria", "ambiguities"):
            with pytest.raises(ValueError):
                model.model_validate({"intent": "explain", field: ["a\x00b"], **extra})
            assert model.model_validate({"intent": "explain", field: [" ok "], **extra})
