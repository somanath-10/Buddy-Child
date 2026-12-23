"""Local-only Temporal process. The gateway and workflow code never create a worker."""

import argparse
import asyncio
import logging
import os
import signal
import socket
from datetime import timedelta
from hashlib import sha256
from typing import TYPE_CHECKING

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.client import Client
from temporalio.worker import Worker

from buddy.shadow_observer.producer import ShadowProducer
from buddy.workflows.contracts import TASK_QUEUE
from buddy.workflows.goal_workflow import GoalWorkflow
from buddy.workflows.local import local_process
from common.database import DatabaseSettings

_LOG = logging.getLogger(__name__)

if TYPE_CHECKING:
    from buddy.workflows.activities import GoalActivities


def build_worker(
    client: Client, activities: "GoalActivities", *, task_queue: str = TASK_QUEUE
) -> Worker:
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[GoalWorkflow],
        activities=[
            activities.load_plan,
            activities.refresh_goal,
            activities.record_uncertainty,
            activities.run_task,
            activities.finish_goal,
        ],
        max_concurrent_activities=8,
        max_concurrent_workflow_tasks=8,
        max_heartbeat_throttle_interval=timedelta(seconds=1),
        graceful_shutdown_timeout=timedelta(seconds=10),
    )


async def _check(client: Client, engine: AsyncEngine, queue: str) -> None:
    async with engine.connect() as conn:
        if await conn.scalar(text("SELECT current_user")) != "buddy_workflow_worker":
            raise RuntimeError("WRONG_WORKER_IDENTITY")
    for kind in (TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY):
        response = await client.workflow_service.describe_task_queue(
            DescribeTaskQueueRequest(
                namespace=client.namespace, task_queue=TaskQueue(name=queue), task_queue_type=kind
            )
        )
        if not any(p.identity == client.identity for p in response.pollers):
            raise RuntimeError("WORKER_NOT_POLLING")


def ask_owner() -> bool:
    """One fixed local walkthrough question only; no client-controlled dispatch options."""
    setting = os.getenv("BUDDY_WORKFLOW_ASK_OWNER", "false")
    if setting not in {"true", "false"}:
        raise RuntimeError("INVALID_OWNER_QUESTION_SETTING")
    return setting == "true"


def fake_publish() -> bool:
    """Trusted test-stack opt-in only. This setting is never an approval."""
    setting = os.getenv("BUDDY_WORKFLOW_FAKE_PUBLISH", "false")
    if setting not in {"true", "false"}:
        raise RuntimeError("INVALID_FAKE_PUBLISH_SETTING")
    return setting == "true"


def _shadow(database: DatabaseSettings) -> ShadowProducer | None:
    if os.getenv("BUDDY_SHADOW_OBSERVER", "false") != "true":
        return None
    password = os.getenv("BUDDY_SHADOW_SUBMITTER_PASSWORD", "")
    if len(password) != 64 or any(char not in "0123456789abcdef" for char in password):
        _LOG.warning("shadow_submitter_unavailable")
        return None
    scoped = database.model_copy(
        update={"user": "buddy_shadow_submitter", "password": SecretStr(password)}
    )
    return ShadowProducer(
        create_async_engine(
            scoped.url(),
            hide_parameters=True,
            pool_size=1,
            max_overflow=0,
            pool_timeout=0.1,
            connect_args={"options": "-c statement_timeout=120 -c lock_timeout=50"},
        )
    )


async def _serve(check: bool) -> None:
    from buddy.workflows.activities import FixtureBehavior, GoalActivities

    database, address, queue = local_process("buddy_workflow_worker")
    fixture = FixtureBehavior(ask_owner=ask_owner(), fake_publish=fake_publish())
    instance = sha256(socket.gethostname().encode()).hexdigest()[:16]
    client = await Client.connect(address, identity=f"buddy-worker-{instance}")
    engine = create_async_engine(database.url(), hide_parameters=True, pool_pre_ping=True)
    shadow = None if check else _shadow(database)
    producer = asyncio.create_task(shadow.run()) if shadow is not None else None
    try:
        if check:
            await _check(client, engine, queue)
            return
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        async with build_worker(
            client,
            GoalActivities(engine, fixture=fixture, shadow=shadow, require_plan_claims=True),
            task_queue=queue,
        ):
            await stop.wait()
    finally:
        if producer is not None and shadow is not None:
            producer.cancel()
            try:
                await producer
            except asyncio.CancelledError:
                pass
            except Exception as error:
                # Shutdown must still dispose both engines if the producer had failed.
                _LOG.warning("shadow_producer_failed error=%s", type(error).__name__)
            await shadow.engine.dispose()
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    asyncio.run(_serve(args.check))


if __name__ == "__main__":
    main()
