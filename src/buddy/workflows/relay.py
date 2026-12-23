"""Relay committed commands to Temporal. Never schedule tasks or mutate business state."""

import argparse
import asyncio
import logging
from collections.abc import Sequence
from datetime import timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from temporalio.api.common.v1 import Payload
from temporalio.client import Client
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from buddy.module_events.postgres import MAX_DELIVERY_ATTEMPTS, Claim, claim_one, finish_claim
from buddy.workflows.contracts import (
    COMMAND_SIGNAL,
    START_COMMAND_MEMO,
    TASK_QUEUE,
    WORKFLOW_NAME,
    start_command_id,
)
from buddy.workflows.local import local_process
from buddy.workflows.reconcile import FinalizationReconciler

_RPC_TIMEOUT = timedelta(seconds=5)
_LOG = logging.getLogger(__name__)
_RETRYABLE = frozenset(
    {
        RPCStatusCode.CANCELLED,
        RPCStatusCode.UNKNOWN,
        RPCStatusCode.DEADLINE_EXCEEDED,
        RPCStatusCode.RESOURCE_EXHAUSTED,
        RPCStatusCode.ABORTED,
        RPCStatusCode.INTERNAL,
        RPCStatusCode.UNAVAILABLE,
    }
)


def workflow_id(goal_id: UUID) -> str:
    return f"goal:{goal_id}"


class _Conflict(Exception):
    """An unrelated execution occupies the ID. Never terminate or replace it."""


class Relay:
    def __init__(self, engine: AsyncEngine, client: Client, task_queue: str = TASK_QUEUE) -> None:
        self.engine = engine
        self.client = client
        self.task_queue = task_queue

    async def _matches(self, payloads: Sequence[Payload], reference: str) -> bool:
        try:
            return await self.client.data_converter.decode(payloads) == [reference]
        except (KeyError, TypeError, ValueError, RuntimeError) as exc:
            # Unreadable history cannot prove ownership or non-delivery.
            raise _Conflict from exc

    async def _confirm_start(self, goal_id: UUID, run_id: str | None) -> str:
        """Check both the current memo and the immutable input of this exact execution."""
        name = workflow_id(goal_id)
        handle = self.client.get_workflow_handle(name, run_id=run_id)
        existing = await handle.describe(rpc_timeout=_RPC_TIMEOUT)
        command = start_command_id(str(goal_id))
        memo = existing.raw_info.memo.fields
        if (
            existing.id != name
            or (run_id and existing.run_id != run_id)
            or existing.workflow_type != WORKFLOW_NAME
            or existing.task_queue != self.task_queue
            or START_COMMAND_MEMO not in memo
            or not await self._matches([memo[START_COMMAND_MEMO]], command)
        ):
            raise _Conflict
        pinned = self.client.get_workflow_handle(name, run_id=existing.run_id)
        async for event in pinned.fetch_history_events(page_size=1, rpc_timeout=_RPC_TIMEOUT):
            if not event.HasField("workflow_execution_started_event_attributes"):
                raise _Conflict
            start = event.workflow_execution_started_event_attributes
            if (
                start.first_execution_run_id != existing.run_id
                or start.original_execution_run_id != existing.run_id
                or START_COMMAND_MEMO not in start.memo.fields
                or not await self._matches([start.memo.fields[START_COMMAND_MEMO]], command)
                or not await self._matches(start.input.payloads, str(goal_id))
            ):
                raise _Conflict
            return existing.run_id
        raise _Conflict

    async def _start(self, claim: Claim) -> str:
        name = workflow_id(claim.goal_id)
        if str(claim.command_id) != start_command_id(str(claim.goal_id)):
            raise _Conflict
        try:
            handle = await self.client.start_workflow(
                WORKFLOW_NAME,
                str(claim.goal_id),
                id=name,
                task_queue=self.task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
                memo={START_COMMAND_MEMO: str(claim.command_id)},
                rpc_timeout=_RPC_TIMEOUT,
            )
            if handle.result_run_id:
                return handle.result_run_id
        except WorkflowAlreadyStartedError as exc:
            return await self._confirm_start(claim.goal_id, exc.run_id)
        return await self._confirm_start(claim.goal_id, None)

    async def _signal(self, claim: Claim) -> str:
        assert claim.run_id is not None
        handle = self.client.get_workflow_handle(workflow_id(claim.goal_id), run_id=claim.run_id)
        command = str(claim.command_id)
        if claim.attempts > 1:
            # A lost ACK may outlive the workflow. Read the pinned run's history
            # before sending again; the workflow also deduplicates racing requests.
            await self._confirm_start(claim.goal_id, claim.run_id)
            async for event in handle.fetch_history_events(rpc_timeout=_RPC_TIMEOUT):
                if event.HasField("workflow_execution_signaled_event_attributes"):
                    signal = event.workflow_execution_signaled_event_attributes
                    if signal.signal_name == COMMAND_SIGNAL and await self._matches(
                        signal.input.payloads, command
                    ):
                        return claim.run_id
        await handle.signal(COMMAND_SIGNAL, command, rpc_timeout=_RPC_TIMEOUT)
        return claim.run_id

    async def deliver_one(self) -> str | None:
        claim = await claim_one(self.engine)
        return await self._deliver(claim) if claim else None

    async def redrive_exhausted(self, command_id: UUID) -> str:
        """One operator request, one exact exhausted command, one attempt. Repeatable."""
        if not isinstance(command_id, UUID):
            raise ValueError("an exact command UUID is required")
        claim = await claim_one(self.engine, redrive=command_id)
        return await self._deliver(claim) if claim else "NOT_ELIGIBLE"

    async def recover_stalled(self) -> str | None:
        """Slow lane: an outage longer than the fast budget must not lose a command."""
        claim = await claim_one(self.engine, stalled=True)
        return await self._deliver(claim) if claim else None

    async def _deliver(self, claim: Claim) -> str:
        error: Literal["TRANSIENT", "EXHAUSTED", "CONFLICT", "REJECTED"] | None = None
        run_id = None
        try:
            async with asyncio.timeout(20):  # shorter than the DB lease
                run_id = await (self._signal(claim) if claim.run_id else self._start(claim))
        except _Conflict:
            error = "CONFLICT"
        except RPCError as exc:
            error = "TRANSIENT" if exc.status in _RETRYABLE else "REJECTED"
        except (TimeoutError, ConnectionError):
            error = "TRANSIENT"
        except Exception as exc:
            # An unknown SDK, codec or transport fault. Delivery stays bounded and
            # at-least-once: a START is confirmed by exact run, and signals deduplicate.
            _LOG.warning("Relay delivery failed unexpectedly: %s", type(exc).__name__)
            error = "TRANSIENT"
        if error == "TRANSIENT" and claim.attempts >= MAX_DELIVERY_ATTEMPTS:
            error = "EXHAUSTED"
        if not await finish_claim(self.engine, claim, run_id=run_id, error=error):
            return "STALE"
        return error or "DELIVERED"


async def _run(check: bool, redrive: UUID | None = None) -> None:
    db, address, queue = local_process("buddy_workflow_relay")
    client = await Client.connect(address)
    engine = create_async_engine(db.url(), hide_parameters=True, pool_pre_ping=True)
    try:
        if check:
            async with engine.connect() as conn:
                if await conn.scalar(text("SELECT current_user")) != "buddy_workflow_relay":
                    raise RuntimeError("WRONG_RELAY_IDENTITY")
                await conn.execute(
                    text("SELECT command_id FROM workflow_bridge.deliveries LIMIT 0")
                )
            if not await client.service_client.check_health(timeout=_RPC_TIMEOUT):
                raise RuntimeError("Temporal is unavailable")
            return
        relay = Relay(engine, client, queue)
        if redrive is not None:
            result = await relay.redrive_exhausted(redrive)
            print(result)
            if result != "DELIVERED":
                raise SystemExit(1)
            return

        reconciler = FinalizationReconciler(engine, client, task_queue=queue)
        while True:
            try:
                await reconciler.poll()
                outcome = await relay.deliver_one() or await relay.recover_stalled()
            except SQLAlchemyError:
                _LOG.warning("Relay transaction unavailable; outstanding claims will expire")
                await asyncio.sleep(1)
                continue
            except Exception as exc:
                # One bad command or page must not stop every later delivery. Its claim
                # expires and is retried within its bounded budget.
                _LOG.warning("Relay iteration failed: %s", type(exc).__name__)
                await asyncio.sleep(1)
                continue
            if outcome is None:
                await asyncio.sleep(0.25)
            elif outcome != "DELIVERED":
                _LOG.warning("Relay command outcome: %s", outcome)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument(
        "--redrive-exhausted",
        type=UUID,
        action="append",
        metavar="COMMAND_UUID",
        help="attempt a single exhausted local command once now; never reset its retry budget",
    )
    args = parser.parse_args()
    targets = args.redrive_exhausted or []
    if len(targets) > 1:
        parser.error("specify only one command UUID")
    asyncio.run(_run(args.check, targets[0] if targets else None))
