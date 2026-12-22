"""Pure task-state rules: the one task transition table.

Execution (buddy.tasks.execution) applies these same rules to stored tasks; it
adds attempt fences and evidence, never another state machine.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum


class TaskStatus(StrEnum):
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    RETRY_WAIT = "RETRY_WAIT"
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
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.VERIFYING,
            TaskStatus.RETRY_WAIT,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.RETRY_WAIT: frozenset({TaskStatus.READY, TaskStatus.CANCELLED}),
    TaskStatus.VERIFYING: frozenset(
        {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    ),
}


_BY_NAME: dict[str, frozenset[str]] = {
    str(state): frozenset(str(target) for target in targets)
    for state, targets in _TRANSITIONS.items()
}


def can_transition(current: str, target: str, *, required: bool) -> bool:
    """Whether a stored status may move to another; versions and fences are checked apart."""
    if target == TaskStatus.SKIPPED and required:
        return False
    return target in _BY_NAME.get(current, frozenset())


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
    if target not in _BY_NAME.get(task.status, frozenset()):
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
