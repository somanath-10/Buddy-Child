"""P10 predecision capture, bounded enqueue and deployment noninterference."""

import asyncio
import json
import os
import shlex
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import ROOT, run

from buddy.plans import validation
from buddy.plans.validation import PlanContext, validate_plan
from buddy.shadow_observer.producer import ShadowProducer


def sample():
    context = PlanContext(uuid4(), 1, "fixture_repo")
    payload = json.loads((ROOT / "contracts/plan.example.json").read_text())
    payload.update(goal_id=str(context.goal_id), scope_digest=context.scope_digest)
    return context, payload


@pytest.mark.gate("P10-T06")
@pytest.mark.unit
def test_shadow_metadata_precedes_selection_and_does_not_change_plan(monkeypatch, record_property):
    context, payload = sample()
    default = validate_plan(payload, context)
    selected_at = []
    select = validation.select_strategy

    def timed(task, plan):
        selected_at.append(datetime.now(UTC))
        return select(task, plan)

    monkeypatch.setattr(validation, "select_strategy", timed)
    decorated = validate_plan(payload, context, capture_shadow=True)
    distinct = validate_plan(payload, context, capture_shadow=True)
    assert default == decorated == distinct
    assert default.canonical == decorated.canonical == distinct.canonical
    server_bound = datetime(2026, 1, 1, tzinfo=UTC)
    anchored = validate_plan(payload, context, capture_shadow=True, shadow_as_of=server_bound)
    assert anchored.canonical == default.canonical and anchored.shadow_intents
    assert all(hint.as_of == server_bound for hint in anchored.shadow_intents)
    assert not default.shadow_intents
    assert len(decorated.shadow_intents) == len(decorated.selections) == len(selected_at) // 3
    for hint, pin, selected in zip(
        decorated.shadow_intents,
        decorated.selections,
        selected_at[: len(decorated.selections)],
        strict=True,
    ):
        assert hint.as_of <= selected
        assert hint.selection_id == pin.selection_id
        assert hint.allowed == (pin.strategy_id,)
        assert hint.context_id not in decorated.canonical
    assert not {hint.context_id for hint in decorated.shadow_intents} & {
        hint.context_id for hint in distinct.shadow_intents
    }
    record_property("shadow_metadata_outside_plan_hash", True)


@pytest.mark.gate("P10-T09")
@pytest.mark.unit
def test_capture_enqueues_without_accessing_a_database_even_when_full(caplog, record_property):
    class NoConnection:
        def __getattr__(self, key):
            pytest.fail(f"Unexpected database access during local enqueue: {key}")

    context, payload = sample()
    plan = validate_plan(payload, context, capture_shadow=True)
    producer = ShadowProducer(NoConnection(), capacity=1)
    producer.offer(plan.shadow_intents)
    producer.offer(plan.shadow_intents)
    assert producer.queue.qsize() == 1
    assert producer.accepted == 0
    assert producer.dropped == 2 * len(plan.shadow_intents) - 1
    assert all(hint.context_id not in caplog.text for hint in plan.shadow_intents)
    record_property("core_database_calls_to_observer", 0)
    record_property("bounded_local_queue", 1)


@pytest.mark.gate("P10-T07")
@pytest.mark.security
def test_shadow_compose_keeps_advice_off_workflow_network(tmp_path: Path, record_property):
    env = tmp_path / "local.env"
    run([sys.executable, "scripts/local_env.py", str(env)])
    command = [
        *shlex.split(os.getenv("COMPOSE", "docker compose")),
        "-f",
        "infrastructure/compose/compose.yml",
        "--env-file",
        str(env),
        "-p",
        f"buddy-p10-config-{uuid4().hex[:8]}",
        "--profile",
        "workflow",
        "--profile",
        "shadow",
        "config",
        "--format",
        "json",
    ]
    safe_env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("BUDDY_", "CHILD_", "COMPOSE_"))
    }
    config = json.loads(run(command, env=safe_env))
    services = config["services"]
    worker, observer, advice = (
        services[name] for name in ("worker", "shadow-observer", "child-advice")
    )
    assert set(worker["networks"]) == {"database", "workflow"}
    assert set(observer["networks"]) == {"database", "shadow-wire"}
    assert set(advice["networks"]) == {"learning-store", "shadow-wire"}
    assert config["networks"]["shadow-wire"]["internal"] is True
    assert not advice.get("ports") and not observer.get("ports")
    assert not any("ADVICE" in name for name in worker["environment"])
    assert set(advice["environment"]) == {
        "CHILD_DB_HOST",
        "CHILD_DB_PORT",
        "CHILD_DB_NAME",
        "CHILD_ADVICE_DB_PASSWORD",
        "CHILD_ADVICE_TOKEN",
        "CHILD_ADVICE_SIGNING_KEY",
        "CHILD_LEARNER_TRUST_LEVEL",
    }
    assert worker["environment"]["BUDDY_SHADOW_OBSERVER"] == "false"
    server, client = advice["environment"], observer["environment"]
    signing_key_is_not_bearer = (
        server["CHILD_ADVICE_SIGNING_KEY"] != server["CHILD_ADVICE_TOKEN"]
        and server["CHILD_ADVICE_SIGNING_KEY"] == client["BUDDY_ADVICE_SIGNING_KEY"]
        and server["CHILD_ADVICE_TOKEN"] == client["BUDDY_ADVICE_TOKEN"]
    )
    assert signing_key_is_not_bearer
    record_property("planner_routes_to_advice", 0)


@pytest.mark.gate("P10-T09")
@pytest.mark.unit
def test_unexpected_submit_error_drops_intent_and_producer_keeps_running(caplog, record_property):
    class Broken:
        calls = 0

        def begin(self):
            Broken.calls += 1
            raise RuntimeError("unexpected driver or codec error")

    context, payload = sample()
    plan = validate_plan(payload, context, capture_shadow=True)
    producer = ShadowProducer(Broken(), capacity=8)

    async def scenario():
        task = asyncio.create_task(producer.run())
        producer.offer(plan.shadow_intents)
        await asyncio.wait_for(producer.queue.join(), timeout=1)
        assert not task.done()
        producer.offer(plan.shadow_intents)
        await asyncio.wait_for(producer.queue.join(), timeout=1)
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert Broken.calls == producer.dropped == 2 * len(plan.shadow_intents)
    assert producer.accepted == 0
    assert "shadow_submit_failed error=RuntimeError" in caplog.text
    assert all(hint.context_id not in caplog.text for hint in plan.shadow_intents)
    record_property("producer_survives_unexpected_error", True)
