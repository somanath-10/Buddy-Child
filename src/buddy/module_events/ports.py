from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class DirectQuery[RequestT, ResponseT](Protocol):
    def query(self, request: RequestT, *, deadline: datetime) -> ResponseT: ...


class DirectCommand[RequestT, ResponseT](Protocol):
    def execute(self, command: RequestT, *, deadline: datetime) -> ResponseT: ...


class DirectPort[QueryT, ResultT, CommandT, ReceiptT](
    DirectQuery[QueryT, ResultT], DirectCommand[CommandT, ReceiptT], Protocol
):
    """Trusted direct calls to a record owner's service."""


class ProgressHint(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    goal_id: UUID
    task_id: UUID | None = None
    observed_version: int = Field(ge=1, le=1_000_000)
    schema_version: Literal[2] = 2
    durability: Literal["volatile"] = "volatile"
    occurred_at: AwareDatetime


class VolatileEventBus(Protocol):
    def publish(self, hint: ProgressHint) -> bool: ...
    def poll(self) -> ProgressHint | None: ...


class CommandKind(StrEnum):
    WORKFLOW_START = "workflow.start"
    WORKFLOW_SIGNAL = "workflow.signal"


class DurableCommand(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    id: UUID
    kind: CommandKind
    subject_ref: UUID


class DurableCommandStore(Protocol):
    """Workflow Bridge writes in the caller's trusted transaction."""

    def append(self, command: DurableCommand) -> DurableCommand: ...
    def get(self, command_id: UUID) -> DurableCommand | None: ...
