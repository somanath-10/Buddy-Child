"""Bounded execution of exactly one registry-pinned, owned synthetic task."""

import asyncio
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from agent_runtime.tools import FixtureView, RunFixtureTests, RuntimeDenied, authorize
from common.runtime_fixture import RunResult, RunTaskSpec, SandboxPort, SandboxReport


class ProposalPort(Protocol):
    async def propose(self, spec: RunTaskSpec, turn: int, observation: str) -> object: ...


class FixtureRunner:
    """Loop-local cancellation, not an attempt scheduler or evidence authority.

    The caller owns durable leases, heartbeats, crash recovery and independent
    verification. A cancellation must unwind the launcher's cleanup before return.
    """

    def __init__(self, sandbox: SandboxPort, model: ProposalPort) -> None:
        self._sandbox = sandbox
        self._model = model
        self._active: dict[UUID, tuple[str, asyncio.Task[RunResult]]] = {}

    @property
    def image_digest(self) -> str:
        return self._sandbox.image_digest

    def _lookup(self, spec: RunTaskSpec) -> asyncio.Task[RunResult] | None:
        entry = self._active.get(spec.attempt_id)
        return entry[1] if entry and entry[0] == spec.digest else None

    def status(self, spec: RunTaskSpec) -> Literal["running", "cancelling", "inactive"]:
        task = self._lookup(spec)
        if task is None or task.done():
            return "inactive"
        return "cancelling" if task.cancelling() else "running"

    def cancel(self, spec: RunTaskSpec) -> bool:
        task = self._lookup(spec)
        return bool(task and not task.cancelling() and task.cancel())

    async def run(self, spec: RunTaskSpec) -> RunResult:
        if type(spec) is not RunTaskSpec:
            raise RuntimeDenied("SPEC_INVALID")
        try:
            spec.validate()
        except (TypeError, ValueError):
            raise RuntimeDenied("SPEC_INVALID") from None
        if self.image_digest != spec.image_digest:
            raise RuntimeDenied("IMAGE_MISMATCH")
        if spec.attempt_id in self._active:
            raise RuntimeDenied("ATTEMPT_ACTIVE")
        remaining = (spec.deadline - datetime.now(UTC)).total_seconds()
        if remaining <= 0:
            raise TimeoutError("TASK_DEADLINE")
        end = asyncio.get_running_loop().time() + min(remaining, spec.timeout_seconds)
        task = asyncio.create_task(self._run_once(spec, end))
        self._active[spec.attempt_id] = (spec.digest, task)
        try:
            return await task
        finally:
            del self._active[spec.attempt_id]

    async def _run_once(self, spec: RunTaskSpec, end: float) -> RunResult:
        def check_live() -> None:
            current = asyncio.current_task()
            if current and current.cancelling():
                raise asyncio.CancelledError
            if datetime.now(UTC) >= spec.deadline or asyncio.get_running_loop().time() >= end:
                raise TimeoutError("TASK_DEADLINE")

        async with asyncio.timeout_at(end):
            view = FixtureView.open(spec)
            previous = spec.digest
            for turn in range(1, spec.max_turns + 1):
                check_live()
                proposal = await self._model.propose(spec, turn, previous)
                check_live()
                tool = authorize(spec, turn, proposal)
                if not isinstance(tool, RunFixtureTests):
                    previous = view.observe(tool)
                    continue
                if not view.ready() or self.image_digest != spec.image_digest:
                    raise RuntimeDenied("FIXTURE_MISMATCH")
                # No model-controlled tool fields are sent to the launcher.
                report = await self._sandbox.run(spec)
                check_live()
                if type(report) is not SandboxReport:
                    raise RuntimeDenied("REPORT_INVALID")
                try:
                    report.validate_reported(spec)
                except (TypeError, ValueError):
                    raise RuntimeDenied("REPORT_INVALID") from None
                return RunResult(spec=spec, report=report, turns=turn)
        raise RuntimeDenied("TURN_LIMIT")
