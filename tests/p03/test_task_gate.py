import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest

from buddy.capability_registry import CapabilityRejected, select_capability
from buddy.plans.validation import PlanContext, PlanRejected
from buddy.tasks import (
    Task,
    TaskConflict,
    TaskStatus,
    can_transition,
    execution,
    ready_tasks,
    transition,
)
from buddy.tasks.execution import Execution, Work

pytestmark = pytest.mark.unit


@pytest.mark.gate("P03-T05")
def test_registry_only_selects_pinned_compatible_capabilities():
    pinned = {"registry_manifest_id": "registry_v1", "strategy_catalog_version": 1}
    assert select_capability("builder.inspect", "repository_review", "inspect_first", 60, **pinned)
    for capability, options in (
        ("researcher.read", {}),
        ("comms.send", {}),
        ("builder.inspect", {"registry_manifest_id": "registry_wrong"}),
        ("builder.inspect", {"strategy_catalog_version": 100}),
    ):
        with pytest.raises(CapabilityRejected):
            select_capability(
                capability, "repository_review", "inspect_first", 60, **(pinned | options)
            )
    with pytest.raises(CapabilityRejected):
        select_capability(
            "reviewer.verify", "regression_test", "test_first", 60, **pinned, write_requested=True
        )


@pytest.mark.gate("P03-T04")
def test_transition_requires_current_version_and_verified_result():
    task = Task("inspect", 1)
    for state, version in ((TaskStatus.COMPLETED, 1), (TaskStatus.READY, 2)):
        with pytest.raises(TaskConflict):
            transition(task, state, expected_version=version, active_revision=1)
    ticking = Task("inspect", 1, status=TaskStatus.VERIFYING)
    with pytest.raises(TaskConflict):
        transition(ticking, TaskStatus.COMPLETED, expected_version=1, active_revision=1)
    result = transition(
        ticking, TaskStatus.COMPLETED, expected_version=1, active_revision=1, verified=True
    )
    assert result.status == TaskStatus.COMPLETED
    assert result.verified and result.version == 2


@pytest.mark.gate("P03-T01")
@pytest.mark.gate("P03-T09")
def test_ready_tasks_require_verified_dependencies_even_when_optional_and_fence_stale_results():
    a = Task("alpha", 1)
    b = Task("beta", 1)

    def names(rows):
        return [getattr(row, "task_id", row) for row in rows]

    assert names(ready_tasks([b, a], active_revision=1, slots=1)) == ["alpha"]
    for required in (True, False):
        upstream = Task("upstream", 1, status=TaskStatus.FAILED, required=required)
        dependent = Task("dependent", 1, depends_on=("upstream",))
        assert not ready_tasks([upstream, dependent], active_revision=1, slots=2)
    skipped = Task("upstream", 1, status=TaskStatus.SKIPPED, required=False)
    assert not ready_tasks([skipped, dependent], active_revision=1, slots=2)
    verified = Task("upstream", 1, status=TaskStatus.COMPLETED, verified=True)
    assert names(ready_tasks([verified, dependent], active_revision=1, slots=2)) == ["dependent"]
    new = Task("dependent", 2)
    assert names(ready_tasks([verified, dependent, new], active_revision=2, slots=2)) == [
        "dependent"
    ]
    with pytest.raises(TaskConflict):
        transition(
            Task("upstream", 1, status=TaskStatus.VERIFYING),
            TaskStatus.COMPLETED,
            expected_version=1,
            active_revision=2,
            verified=True,
        )


@pytest.mark.gate("P03-T04")
def test_execution_uses_the_one_task_transition_table():
    # The retry and cancellation edges used by Execution are part of the pure rules.
    for current, target in (
        (TaskStatus.RUNNING, TaskStatus.RETRY_WAIT),
        (TaskStatus.RETRY_WAIT, TaskStatus.READY),
        (TaskStatus.RETRY_WAIT, TaskStatus.CANCELLED),
        (TaskStatus.VERIFYING, TaskStatus.CANCELLED),
    ):
        task = Task("inspect", 1, status=current)
        assert transition(task, target, expected_version=1, active_revision=1).status == target
    for current, target, required in (
        ("PENDING", "RUNNING", True),
        ("RETRY_WAIT", "RUNNING", True),
        ("PENDING", "SKIPPED", True),
        ("COMPLETED", "CANCELLED", True),
        ("WAITING_OWNER", "READY", True),
    ):
        assert not can_transition(current, target, required=required)
    assert can_transition("PENDING", "SKIPPED", required=False)
    assert not hasattr(execution, "TRANSITIONS")

    async def move(status: str, target: str, *, required: bool) -> None:
        work = Execution(None, uuid4(), PlanContext(uuid4(), 1, "fixture_repo"), "d")  # type: ignore[arg-type]
        task = SimpleNamespace(required=required)
        item = Work(task, None, status, 1, 0)  # type: ignore[arg-type]
        await work.move(item, target)

    # Refused before any database access.
    for status, target, required in (("PENDING", "SKIPPED", True), ("RETRY_WAIT", "RUNNING", True)):
        with pytest.raises(PlanRejected, match="INVALID_TASK_TRANSITION"):
            asyncio.run(move(status, target, required=required))
