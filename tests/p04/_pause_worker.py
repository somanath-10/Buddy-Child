"""P04-T02 fault injection process. No application configuration enables this."""

import asyncio

from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.local import local_process
from buddy.workflows.worker import build_worker


async def run() -> None:
    database, address, queue = local_process("buddy_workflow_worker")
    assert database.name.startswith("buddy_test_") and address.startswith("127.0.0.1:")
    client = await Client.connect(address, identity="p04-interrupted-worker")
    engine = create_async_engine(database.url(), hide_parameters=True)
    # Pause in the dangerous interval: the effect exists but Temporal has no ACK.
    fault = FixtureBehavior(pause_task="verify", pause_seconds=25, pause_after_commit=True)
    async with build_worker(client, GoalActivities(engine, fixture=fault), task_queue=queue):
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(run())
