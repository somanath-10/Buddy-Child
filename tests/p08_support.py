"""Disposable direct Activity harness. Full Temporal scheduling is exercised separately."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from uuid import UUID, uuid4

from conftest import GitHubTestDatabase, create_runtime_goal
from fastapi.testclient import TestClient
from p05_support import command, scoped
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from temporalio.testing import ActivityEnvironment

from agent_runtime import FixtureRunner
from buddy.artifact_service import ArtifactService
from buddy.gateway.app import create_app
from buddy.model_gateway.fixture import FixtureModel
from buddy.model_gateway.service import ModelGateway
from buddy.module_events.postgres import claim_one, finish_claim
from buddy.workflows.activities import GoalActivities
from buddy.workflows.contracts import WORKFLOW_NAME, TaskRequest
from buddy.workflows.runtime import RuntimeDispatch
from executor.service import Executor
from fixture_launcher import DockerSandbox
from fixture_launcher.worker import _LaunchOnly
from integrations.fake_provider import FakeProvider
from integrations.github.reconcile import GitReadback
from integrations.github.write_adapter import GitWriteAdapter
from integrations.object_store.minio import EncryptedMinio


@dataclass
class Publication:
    db: GitHubTestDatabase
    store: EncryptedMinio
    bridge: AsyncEngine
    activities: GoalActivities
    executor: Executor
    environments: dict[UUID, ActivityEnvironment] = field(default_factory=dict)

    async def create(self) -> UUID:
        goal = await asyncio.to_thread(create_runtime_goal, self.db)
        env = ActivityEnvironment()
        run = str(uuid4())
        start = await claim_one(self.bridge)
        assert start and start.goal_id == goal and start.run_id is None
        assert await finish_claim(self.bridge, start, run_id=run)
        env.info = replace(
            env.info, workflow_type=WORKFLOW_NAME, workflow_id=f"goal:{goal}", workflow_run_id=run
        )
        self.environments[goal] = env
        plan = await env.run(self.activities.load_plan, str(goal))
        await self.complete_tasks(goal, plan.revision)
        return goal

    async def complete_tasks(self, goal, revision):
        env = self.environments[goal]
        for key in ("patch", "verify"):
            result = await env.run(self.activities.run_task, TaskRequest(str(goal), revision, key))
            assert result.verified

    def _api(self):
        return TestClient(
            create_app(self.db.settings, self.db.gateway, artifact_store=self.store.read_only())
        )

    def preview(self, action_id):
        with self._api() as client:
            response = client.get(f"/api/v1/actions/{action_id}", **scoped(self.db))
            assert response.status_code == 200, response.text
            return response.json()

    async def decide(self, action_id, decision="approve"):
        preview = self.preview(action_id)
        data = command(preview, decision)
        options = scoped(self.db)
        options["headers"]["Idempotency-Key"] = str(uuid4())
        route = "revoke" if decision == "revoke" else "approval"
        with self._api() as client:
            response = client.post(f"/api/v1/actions/{action_id}/{route}", json=data, **options)
            assert response.status_code == 202, response.text
        await self.ack_signal(UUID(preview["action"]["goal_id"]))
        return UUID(data["approval_id"])

    async def ack_signal(self, goal):
        signal = await claim_one(self.bridge)
        assert signal and signal.goal_id == goal
        assert signal.run_id == self.environments[goal].info.workflow_run_id
        assert await finish_claim(self.bridge, signal, run_id=signal.run_id)

    async def propose(self, goal, *, approve=False):
        env = self.environments[goal]
        plan = await env.run(self.activities.refresh_goal, str(goal))
        assert plan.action_state == "NEEDS_APPROVAL" and plan.wait_reason == "ACTION_APPROVAL"
        key = UUID(plan.action_id)
        if approve:
            await self.decide(key)
            plan = await env.run(self.activities.refresh_goal, str(goal))
            assert plan.action_id == str(key) and plan.action_state == "APPROVED"
        return key


@asynccontextmanager
async def publication(db, store, *, github=None):
    core = create_async_engine(db.worker.url(), hide_parameters=True)
    private = create_async_engine(db.executor.url(), hide_parameters=True)
    bridge = create_async_engine(db.relay.url(), hide_parameters=True)
    try:
        sandbox = await DockerSandbox.build()
        runner = FixtureRunner(_LaunchOnly(sandbox), FixtureModel(ModelGateway(core)))
        activities = GoalActivities(
            core,
            runtime=RuntimeDispatch(runner, sandbox),
            artifacts=ArtifactService(core, store),
            github=GitReadback(db.github_reader.url()),
        )
        executor = Executor(
            private,
            FakeProvider(db.provider.url()),
            github=github if github is not None else GitWriteAdapter(db.provider.url()),
        )
        yield Publication(db, store, bridge, activities, executor)
    finally:
        await bridge.dispose()
        await private.dispose()
        await core.dispose()
