"""Small, versioned references only. No goal, question, answer or evidence text in history."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

WORKFLOW_NAME = "GoalWorkflow"
TASK_QUEUE = "buddy-goals-v1"
EXECUTOR_QUEUE = "buddy-executor-v1"
COMMAND_SIGNAL = "command"
START_COMMAND_MEMO = "start_command"
FINALIZATION_MEMO = "finalization"
FINALIZATION_UNCONFIRMED = "UNCONFIRMED"


def start_command_id(goal_id: str) -> str:
    """Durable idempotency reference used by the transactional start outbox."""
    return str(uuid5(NAMESPACE_URL, f"buddy:goal:{goal_id}:start:{goal_id}"))


@dataclass(frozen=True)
class TaskRef:
    task_id: str
    depends_on: list[str]
    required: bool = True
    verified: bool = False


@dataclass(frozen=True)
class PlanSnapshot:
    revision: int
    tasks: list[TaskRef]
    question_id: str | None = None
    expires_at_ms: int | None = None
    cancelled: bool = False
    decision: str | None = None
    # Additive fields: P04 histories deserialize without an action branch.
    wait_reason: str | None = None
    action_id: str | None = None
    action_state: str | None = None
    action_version: int | None = None
    # P08: an explicit stage, never an executable payload or credential.
    github_operation: str | None = None
    publication_blocked: bool = False


@dataclass(frozen=True)
class TaskRequest:
    goal_id: str
    revision: int
    task_id: str


@dataclass(frozen=True)
class TaskResult:
    task_id: str
    status: str
    verified: bool = False


@dataclass(frozen=True)
class ActionRef:
    goal_id: str
    revision: int
    action_id: str
    action_version: int


@dataclass(frozen=True)
class FinishRequest:
    goal_id: str
    revision: int
    reason: str
