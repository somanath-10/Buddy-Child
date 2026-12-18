"""Pure task-state rules. No workers, leases or execution in P03."""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum


class TaskStatus(StrEnum):
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    SKIPPED = "SKIPPED"


class TaskConflict(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Task:
    task_id: str
    revision: int
    depends_on: tuple[str, ...] = ()
    required: bool = True
    status: TaskStatus = TaskStatus.PENDING
    version: int = 1
    verified: bool = False


_TRANSITIONS = {
    TaskStatus.PENDING: frozenset({TaskStatus.READY, TaskStatus.CANCELLED, TaskStatus.SKIPPED}),
    TaskStatus.READY: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
    TaskStatus.RUNNING: frozenset({TaskStatus.VERIFYING, TaskStatus.FAILED, TaskStatus.CANCELLED}),
    TaskStatus.VERIFYING: frozenset({TaskStatus.COMPLETED, TaskStatus.FAILED}),
}


def _dependencies_satisfied(task: Task, dependencies: Iterable[Task]) -> bool:
    relevant = {item.task_id: item for item in dependencies if item.revision == task.revision}
    return all(
        (item := relevant.get(key)) is not None
        and item.status == TaskStatus.COMPLETED
        and item.verified
        for key in task.depends_on
    )


def transition(
    task: Task,
    target: TaskStatus,
    *,
    expected_version: int,
    active_revision: int,
    dependencies: Iterable[Task] = (),
    verified: bool = False,
) -> Task:
    if task.version != expected_version or task.revision != active_revision:
        raise TaskConflict("STALE_TASK_VERSION_OR_REVISION")
    if target not in _TRANSITIONS.get(task.status, frozenset()):
        raise TaskConflict("INVALID_TASK_TRANSITION")
    if target == TaskStatus.READY and not _dependencies_satisfied(task, dependencies):
        raise TaskConflict("TASK_DEPENDENCIES_UNSATISFIED")
    if target == TaskStatus.SKIPPED and task.required:
        raise TaskConflict("REQUIRED_TASK_CANNOT_SKIP")
    if target == TaskStatus.COMPLETED and not verified:
        raise TaskConflict("TASK_VERIFICATION_REQUIRED")
    return replace(
        task,
        status=target,
        version=task.version + 1,
        verified=target == TaskStatus.COMPLETED and verified,
    )


def ready_tasks(tasks: Iterable[Task], *, active_revision: int, slots: int) -> tuple[Task, ...]:
    if type(slots) is not int or not 0 <= slots <= 30:
        raise ValueError("TASK_SLOT_LIMIT")
    active = tuple(item for item in tasks if item.revision == active_revision)
    if len({item.task_id for item in active}) != len(active):
        raise TaskConflict("DUPLICATE_ACTIVE_TASK_ID")
    candidates = sorted(
        (
            task
            for task in active
            if task.status in {TaskStatus.PENDING, TaskStatus.READY}
            and _dependencies_satisfied(task, active)
        ),
        key=lambda item: item.task_id,
    )
    return tuple(candidates[:slots])
