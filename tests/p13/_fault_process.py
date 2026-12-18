"""Test-private child processes for deterministic SIGKILL in an owned fixture."""

import asyncio
import os
import sys
from contextlib import contextmanager

import uvicorn
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from common.database import DatabaseSettings
from executor.service import Executor
from integrations.fake_provider import FakeProvider
from integrations.github.write_adapter import GitWriteAdapter


class Server(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        yield


class PauseResponse:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def before_send(message):
            if (
                scope["type"] == "http"
                and scope["path"] == "/api/v1/goals"
                and scope["method"] == "POST"
                and message["type"] == "http.response.start"
                and message["status"] == 202
            ):
                print("COMMITTED_BEFORE_HTTP_REPLY", flush=True)
                await asyncio.Event().wait()
            await send(message)

        await self.app(scope, receive, before_send)


async def serve():
    app = create_app()
    if os.environ.get("P13_FAULT_POINT") == "api-after-commit":
        app = PauseResponse(app)
    await Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            fd=int(os.environ["P13_TEST_FD"]),
            access_log=False,
            proxy_headers=False,
            log_level="error",
        )
    ).serve()


async def execute_fixture():
    db = DatabaseSettings()
    if db.host != "127.0.0.1" or not db.name.startswith("buddy_test_"):
        raise ValueError("owned disposable executor DB required")
    if db.user != "buddy_executor_service":
        raise ValueError("owned disposable executor role required")
    secret = os.environ["P13_PROVIDER_DB_PASSWORD"]
    target = db.url().set(username="buddy_fake_provider", password=secret)
    point = os.environ["P13_FAULT_POINT"]

    class PauseDispatch(GitWriteAdapter):
        async def execute(self, *args):
            if point == "executor-after-effect":
                await super().execute(*args)
            elif point != "executor-before-effect":
                raise ValueError("invalid disposable failure point")
            print("EXECUTOR_DISPATCH_BOUNDARY", flush=True)
            await asyncio.Event().wait()
            raise RuntimeError("fixture should be stopped")

    engine = create_async_engine(db.url(), hide_parameters=True)
    try:
        await Executor(engine, FakeProvider(target), github=PauseDispatch(target)).execute(
            os.environ["P13_TEST_ACTION"]
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    match sys.argv[1]:
        case "api":
            asyncio.run(serve())
        case "executor":
            asyncio.run(execute_fixture())
        case _:
            raise SystemExit(2)
