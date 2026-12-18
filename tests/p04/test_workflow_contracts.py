"""Immutable v1 replay and fail-closed tests, independent of live worker processes."""

import asyncio
import json
from pathlib import Path

import pytest
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer

from buddy.workflows.contracts import PlanSnapshot, TaskRef
from buddy.workflows.goal_workflow import GoalWorkflow, ready_batch, valid_plan
from buddy.workflows.worker import ask_owner

pytestmark = pytest.mark.unit


@pytest.mark.gate("P04-T06")
def test_compatibility_with_prior_v1_history(record_property):
    # Captured after a SIGKILL and retry on the isolated P04 stack. No worker
    # identities, host names, prompts, answers or credentials retained.
    raw = json.loads((Path(__file__).parent / "fixtures/goal-v1.json").read_text())
    history = WorkflowHistory.from_json(raw.pop("workflow_id"), raw)

    async def replay():
        return await Replayer(workflows=[GoalWorkflow]).replay_workflow(history)

    assert asyncio.run(replay()).replay_failure is None
    record_property("archived_history_events_replayed", len(history.events))


@pytest.mark.gate("P04-T01")
def test_invalid_dependencies_and_plan_budget_fail_before_dispatch():
    a, b = TaskRef("a", []), TaskRef("b", ["a"])
    cases = [
        PlanSnapshot(0, [a]),
        PlanSnapshot(4, [a]),
        PlanSnapshot(1, []),
        PlanSnapshot(1, [TaskRef(str(i), []) for i in range(31)]),
        PlanSnapshot(1, [a, a]),
        PlanSnapshot(1, [TaskRef("a", ["b"]), b]),
        PlanSnapshot(1, [b]),
        PlanSnapshot(1, [a, TaskRef("b", ["a"], verified=True)]),
        PlanSnapshot(1, [a, TaskRef("b", ["a", "a"])]),
    ]
    assert all(not valid_plan(plan) for plan in cases)
    valid = PlanSnapshot(2, [b, TaskRef("a", [], required=False)])
    assert valid_plan(valid)
    assert ready_batch(valid, set()) == ["a"]
    assert ready_batch(valid, {"a"}) == []  # optional failure never unblocks its child


@pytest.mark.security
def test_question_walkthrough_disabled_by_default(monkeypatch):
    key = "BUDDY_WORKFLOW_ASK_OWNER"
    monkeypatch.delenv(key, raising=False)
    assert not ask_owner()
    monkeypatch.setenv(key, "true")
    assert ask_owner()
    monkeypatch.setenv(key, "false")
    assert not ask_owner()
    for value in ("ask", "TRUE", "1", "", " false", "approve"):
        monkeypatch.setenv(key, value)
        with pytest.raises(RuntimeError, match="INVALID_OWNER_QUESTION_SETTING"):
            ask_owner()
