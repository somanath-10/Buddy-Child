"""Process used only to interrupt a real P06 Activity with an owned sleeping fixture."""

import asyncio
import signal

from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

from buddy.workflows.local import local_process
from fixture_launcher import DockerSandbox
from fixture_launcher.docker import _Check
from fixture_launcher.worker import build_fixture_worker


class Paused(DockerSandbox):
    async def run(self, spec):
        await self._execute(spec, _Check.PAUSE)
        raise RuntimeError("Pause was not interrupted")


async def main():
    database, address, queue = local_process("buddy_workflow_worker")
    client = await Client.connect(address, identity="p06-pause-worker")
    engine = create_async_engine(database.url(), hide_parameters=True)
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    try:
        sandbox = await Paused.build()
        async with await build_fixture_worker(
            client, engine, sandbox, task_queue=queue, require_plan_claims=False
        ):
            await stop.wait()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
