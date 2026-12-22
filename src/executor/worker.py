"""Local-only, separately credentialed Temporal worker. No HTTP or workflow registration."""

import argparse
import asyncio
import os
import signal
import socket
from datetime import timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio import activity
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.client import Client
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from buddy.workflows.contracts import EXECUTOR_QUEUE
from buddy.workflows.local import local_process
from executor import late
from executor.service import Executor
from integrations.fake_provider import FakeProvider


class Activities:
    def __init__(self, executor: Executor):
        self.executor = executor

    async def _run(self, action_id: str, *, read_only: bool) -> str:
        if not activity.in_activity():
            return "DENIED"
        try:
            method = self.executor.reconcile if read_only else self.executor.execute
            return await method(action_id)
        except Exception:
            # Do not serialize raw SQL, parameters, adapter errors or secrets.
            # A crash may have followed dispatch. The workflow can only reconcile.
            raise ApplicationError(
                "EXECUTOR_UNCONFIRMED", type="UNCERTAIN", non_retryable=True
            ) from None

    @activity.defn(name="execute_action")
    async def execute_action(self, action_id: str) -> str:
        return await self._run(action_id, read_only=False)

    @activity.defn(name="reconcile_action")
    async def reconcile_action(self, action_id: str) -> str:
        return await self._run(action_id, read_only=True)


def build_worker(client: Client, executor: Executor) -> Worker:
    activities = Activities(executor)
    return Worker(
        client,
        task_queue=EXECUTOR_QUEUE,
        activities=[activities.execute_action, activities.reconcile_action],
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
    )


async def _serve(check: bool, recheck_action: UUID | None = None) -> None:
    if os.getenv("BUDDY_ENABLE_FAKE_EXECUTOR") != "1":
        raise RuntimeError("FAKE_EXECUTOR_DISABLED")
    database, address, _ = local_process("buddy_executor_service")
    provider = FakeProvider.from_env()
    await provider.check()
    github = None
    if os.getenv("BUDDY_ENABLE_FAKE_GITHUB") == "1":
        from integrations.github.write_adapter import GitWriteAdapter

        github = GitWriteAdapter.from_env()
        await github.check()
    engine = create_async_engine(database.url(), hide_parameters=True, pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            if await conn.scalar(text("SELECT current_user")) != "buddy_executor_service":
                raise RuntimeError("WRONG_EXECUTOR_IDENTITY")
        executor = Executor(engine, provider, github=github)
        if recheck_action is not None:
            result = await late.recheck(executor, recheck_action)
            print(result)
            if result not in {"SUCCEEDED", "FAILED_DEFINITE"}:
                raise SystemExit(1)
            return
        instance = sha256(socket.gethostname().encode()).hexdigest()[:16]
        client = await Client.connect(address, identity=f"buddy-executor-{instance}")
        if check:
            response = await client.workflow_service.describe_task_queue(
                DescribeTaskQueueRequest(
                    namespace=client.namespace,
                    task_queue=TaskQueue(name=EXECUTOR_QUEUE),
                    task_queue_type=TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY,
                )
            )
            if not any(p.identity == client.identity for p in response.pollers):
                raise RuntimeError("EXECUTOR_NOT_POLLING")
            return
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        async with build_worker(client, executor), asyncio.TaskGroup() as tasks:
            tasks.create_task(late.LateReconciler(executor).run(stop))
            await stop.wait()
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument(
        "--recheck",
        type=UUID,
        metavar="ACTION_UUID",
        help="read the provider once for one unresolved action of an ended goal; never sends",
    )
    args = parser.parse_args()
    asyncio.run(_serve(args.check, args.recheck))


if __name__ == "__main__":
    main()
