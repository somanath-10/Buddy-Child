"""The opt-in fixture worker requires durable plan-generation claims, like the service worker."""

import asyncio
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT
from sqlalchemy.ext.asyncio import create_async_engine

from fixture_launcher import worker as fixture_worker

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P06-T05")]


class Sandbox:
    image_digest = "a" * 64

    async def reap(self, _spec=None) -> int:
        return 0

    async def run(self, _spec):
        raise AssertionError("no launch while composing a worker")


@pytest.mark.parametrize("opt_out", [False, True])
def test_fixture_worker_requires_plan_generation_claims(runtime_database, monkeypatch, opt_out):
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0021_plan_generation_claims")
    built = []
    monkeypatch.setattr(
        fixture_worker, "build_worker", lambda _client, activities, **_: built.append(activities)
    )
    client = SimpleNamespace(
        service_client=SimpleNamespace(config=SimpleNamespace(target_host="127.0.0.1:7233"))
    )

    async def compose():
        engine = create_async_engine(runtime_database.worker.url(), hide_parameters=True)
        try:
            options = {"require_plan_claims": False} if opt_out else {}
            await fixture_worker.build_fixture_worker(
                client,  # type: ignore[arg-type]
                engine,
                Sandbox(),  # type: ignore[arg-type]
                task_queue="p06-fixture-claims",
                **options,
            )
        finally:
            await engine.dispose()

    asyncio.run(compose())
    assert [activities.require_plan_claims for activities in built] == [not opt_out]
