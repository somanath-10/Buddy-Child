"""Recover only unresolved terminal runs. Never start, signal or retry work."""

import asyncio
import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.exceptions import TemporalError
from temporalio.service import RPCError, RPCStatusCode

from buddy.workflows.contracts import (
    FINALIZATION_MEMO,
    FINALIZATION_UNCONFIRMED,
    START_COMMAND_MEMO,
    TASK_QUEUE,
    WORKFLOW_NAME,
    start_command_id,
)
from buddy.workflows.signals import canonical_id

_LOG = logging.getLogger(__name__)
_PAGE_SIZE = 8
_POLL_SECONDS = 5
_RPC_TIMEOUT = timedelta(seconds=1)
# A delivered run that Temporal no longer has (retention purge, lost store) can never
# finalize. Ask for review only after repeated sightings over a grace period; the
# database also refuses it until the run is older than any run can live.
NOT_FOUND = "NOT_FOUND"
_MISSING_SIGHTINGS = 3
_MISSING_GRACE_SECONDS = 600.0
_MISSING_TRACKED = 1024


class FinalizationReconciler:
    """One rotating, time-bounded page per interval in the private relay."""

    def __init__(self, engine: AsyncEngine, client: Client, task_queue: str = TASK_QUEUE) -> None:
        self._engine = engine
        self._client = client
        self._queue = task_queue
        self._after: UUID | None = None
        self._next_poll = 0.0
        # In memory only: a restart restarts the grace period, it never shortens it.
        self._missing: dict[tuple[UUID, str], tuple[float, int]] = {}

    async def poll(self) -> None:
        now = asyncio.get_running_loop().time()
        if now < self._next_poll:
            return
        self._next_poll = now + _POLL_SECONDS
        try:
            async with asyncio.timeout(2):
                async with self._engine.connect() as conn:
                    rows = await conn.execute(
                        text(
                            "SELECT goal_id, run_id, command_id "
                            "FROM workflow_bridge.review_candidates(:after, :size)"
                        ),
                        {"after": self._after, "size": _PAGE_SIZE},
                    )
                    candidates = rows.all()
                # No database lock or connection is held across Temporal calls.
                for goal, run, command in candidates:
                    # Even a missing or unavailable run must not starve later goals.
                    self._after = goal
                    try:
                        reason = await self._reason(goal, run, command)
                    except (TemporalError, OSError, KeyError, RuntimeError, ValueError, TypeError):
                        # Malformed memo/result payloads are not proof of failure.
                        _LOG.warning("Terminal run could not be confirmed; deferred")
                        continue
                    if reason is not None:
                        async with self._engine.begin() as conn:
                            applied = await conn.scalar(
                                text(
                                    "SELECT workflow_bridge.require_review("
                                    ":goal, :run, :command, :reason)"
                                ),
                                {"goal": goal, "run": run, "command": command, "reason": reason},
                            )
                        if applied:
                            self._missing.pop((goal, run), None)
                            _LOG.warning("Terminal run quarantined for review: %s", reason)
                        else:
                            # Already closed, too young to be missing, or an older schema.
                            _LOG.warning("Terminal run review not applied: %s", reason)
                if len(candidates) < _PAGE_SIZE:
                    self._after = None
        except (SQLAlchemyError, OSError):  # includes the aggregate asyncio.timeout deadline
            _LOG.warning("Terminal reconciliation unavailable; retrying on next rotation")

    async def _reason(self, goal: UUID, run: str, command: UUID) -> str | None:
        if not canonical_id(run) or str(command) != start_command_id(str(goal)):
            return None
        name = f"goal:{goal}"
        handle = self._client.get_workflow_handle(name, run_id=run)
        try:
            desc = await handle.describe(rpc_timeout=_RPC_TIMEOUT)
        except RPCError as error:
            if error.status != RPCStatusCode.NOT_FOUND:
                raise
            return self._missing_run(goal, run)
        self._missing.pop((goal, run), None)
        if (
            desc.id != name
            or desc.run_id != run
            or desc.workflow_type != WORKFLOW_NAME
            or desc.task_queue != self._queue
            or await desc.memo_value(START_COMMAND_MEMO, None) != str(command)
        ):
            return None
        if desc.status in (
            WorkflowExecutionStatus.FAILED,
            WorkflowExecutionStatus.TIMED_OUT,
            # External closure bypasses the application's normal cancel and
            # finalization path. Review the exact run; never replay its work.
            WorkflowExecutionStatus.CANCELED,
            WorkflowExecutionStatus.TERMINATED,
        ):
            return desc.status.name
        if (
            desc.status == WorkflowExecutionStatus.COMPLETED
            and await desc.memo_value(FINALIZATION_MEMO, None) == FINALIZATION_UNCONFIRMED
            and await handle.result(follow_runs=False, rpc_timeout=_RPC_TIMEOUT)
            == "REQUIRES_REVIEW"
        ):
            return FINALIZATION_UNCONFIRMED
        return None

    def _missing_run(self, goal: UUID, run: str) -> str | None:
        now = asyncio.get_running_loop().time()
        if (goal, run) not in self._missing and len(self._missing) >= _MISSING_TRACKED:
            self._missing.clear()  # Bounded memory; this only delays a review.
        first, sightings = self._missing.get((goal, run), (now, 0))
        self._missing[(goal, run)] = (first, sightings + 1)
        if sightings + 1 >= _MISSING_SIGHTINGS and now - first >= _MISSING_GRACE_SECONDS:
            return NOT_FOUND
        _LOG.warning("Delivered run not found; review deferred")
        return None
