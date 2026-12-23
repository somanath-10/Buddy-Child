"""Trusted Activity-side adapter. No scheduler, model output or Docker CLI in workflow history."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio import activity
from temporalio.exceptions import ApplicationError

from buddy.goals.workflow import locked_goal
from buddy.plans.validation import PlanRejected
from buddy.tasks.execution import Attempt, heartbeat
from buddy.verification.runtime import (
    FailedReceipt,
    VerificationFailed,
    VerifiedReceipt,
    verify_independently,
)
from buddy.workflows.contracts import TaskRequest
from common.runtime_fixture import (
    DEFINITE_SANDBOX_FAILURES,
    RunResult,
    RunTaskSpec,
    SandboxError,
    SandboxPort,
)


@asynccontextmanager
async def alive() -> AsyncIterator[None]:
    """Tell Temporal this worker is running, including during storage and cleanup I/O.

    This is liveness only. Fences, owner scope and cancellation are still checked by
    _pulse, and the start-to-close timeout still bounds an Activity that hangs.
    """
    if not activity.in_activity():
        yield
        return

    async def beat() -> None:
        while True:
            activity.heartbeat()
            await asyncio.sleep(1)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class Runner(Protocol):
    async def run(self, spec: RunTaskSpec) -> RunResult: ...


class ManagedSandbox(SandboxPort, Protocol):
    async def reap(self, spec: RunTaskSpec | None = None) -> int: ...


async def _pulse(
    engine: AsyncEngine, request: TaskRequest, attempt: Attempt, spec: RunTaskSpec
) -> bool:
    """Every heartbeat rechecks the admitted run and current owner, revision and fence."""
    async with locked_goal(engine, request.goal_id) as state:
        if state.cancelled:
            return False
        if state.goal.status != "RUNNING" or state.requires_publish:
            raise PlanRejected("STALE_GOAL")
        work = await state.execution(request.revision)
        if await work.running_spec(work.work[request.task_id]) != spec:
            raise PlanRejected("STALE_ATTEMPT")
        await heartbeat(state.conn, attempt, spec=spec)
    activity.heartbeat(str(attempt.id), attempt.fence)
    return True


@dataclass(frozen=True, slots=True)
class RuntimeDispatch:
    runner: Runner
    sandbox: ManagedSandbox

    async def retire(self, prior: RunTaskSpec, delivery: int) -> None:
        """No DB locks during host cleanup; claim rechecks the exact prior spec."""
        activity.heartbeat(str(prior.attempt_id), prior.fence)
        try:
            # The next fence is a cleanup ceiling only, not a task allocation.
            await self.sandbox.reap(replace(prior, fence=delivery))
        except Exception:
            # The SDK must never serialize a subprocess or launcher exception.
            raise ApplicationError("CLEANUP_UNCONFIRMED", type="SANDBOX") from None

    async def _execute(
        self, engine: AsyncEngine, request: TaskRequest, attempt: Attempt, spec: RunTaskSpec
    ) -> VerifiedReceipt | None:
        try:
            result = await self.runner.run(spec)
        except ApplicationError:
            # A runner error is not an SDK decision or a trusted diagnostic.
            raise ValueError("RUNTIME_REJECTED") from None
        # Even a fast runner may have crossed a cancellation or fence change.
        if not await _pulse(engine, request, attempt, spec):
            return None
        return await verify_independently(spec, result, self.sandbox)

    async def run(
        self, engine: AsyncEngine, request: TaskRequest, attempt: Attempt, spec: RunTaskSpec
    ) -> VerifiedReceipt | FailedReceipt | None:
        seconds = min(spec.timeout_seconds, (spec.deadline - datetime.now(UTC)).total_seconds())
        if seconds <= 0:
            return None
        try:
            async with asyncio.timeout(seconds):
                if not await _pulse(engine, request, attempt, spec):
                    return None
                child = asyncio.create_task(self._execute(engine, request, attempt, spec))
                try:
                    while not child.done():
                        done, _ = await asyncio.wait({child}, timeout=0.5)
                        if not done and not await _pulse(engine, request, attempt, spec):
                            return None
                    return child.result()
                finally:
                    # Join the launcher's cleanup before acknowledging cancellation
                    # or returning evidence. asyncio.CancelledError still propagates.
                    if not child.done():
                        child.cancel()
                        with suppress(asyncio.CancelledError):
                            await child
        except VerificationFailed as error:
            # Verification's own launch failed the pinned test. Tasks still fails the attempt.
            return error.receipt
        except (ValueError, TimeoutError):
            # Typed model/tool denial, invalid evidence or exhausted local budget.
            return None
        except SandboxError as error:
            if str(error) in DEFINITE_SANDBOX_FAILURES:
                # Cleanup was joined and no output is trusted: a failed attempt.
                return None
            raise ApplicationError("RUNTIME_UNCONFIRMED", type="SANDBOX") from None
        except ApplicationError:
            raise
        except Exception:
            # Leave the current attempt available for scoped reaping on redelivery.
            raise ApplicationError("RUNTIME_UNCONFIRMED", type="SANDBOX") from None
