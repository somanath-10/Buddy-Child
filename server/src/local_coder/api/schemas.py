"""Versioned HTTP contracts. OpenAPI is generated from these models and routes."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateRun(StrictModel):
    project_path: str = Field(min_length=1, description="Absolute path to one existing local project")
    task: str = Field(min_length=1, max_length=20000)
    verify_command: str | None = Field(default=None, max_length=4000)
    allow_network: bool = False
    max_steps: int = Field(default=80, ge=1, le=200)
    max_minutes: int = Field(default=60, ge=1, le=180)


class RunView(StrictModel):
    id: str
    status: str
    spec: CreateRun
    artifact_path: str | None = None
    result: dict[str, Any] | None = None
    created_at: str


class EventView(StrictModel):
    sequence: int
    kind: str
    payload: dict[str, Any]
    created_at: str


class ApprovalView(StrictModel):
    id: str
    run_id: str
    action: str
    details: dict[str, Any]
    challenge: str
    status: Literal["pending", "approved", "denied"]
    created_at: str


class RunDetail(StrictModel):
    run: RunView
    events: list[EventView]
    approval: ApprovalView | None


class Decision(StrictModel):
    challenge: str = Field(min_length=16, max_length=128)
    decision: Literal["approve", "deny"]


class Health(StrictModel):
    status: Literal["ok"] = "ok"
    version: str = "0.1.0"
    model: str = "local-coder"
    permissions: Literal["required-for-every-action"] = "required-for-every-action"


class ErrorBody(StrictModel):
    detail: str | list[dict[str, Any]]


class PatchView(StrictModel):
    patch: str
    files: list[dict[str, Any]]


class ActionAccepted(StrictModel):
    status: str
