"""Explicit host-only composition for disposable loopback fixtures.

Nothing in the gateway, normal worker or Compose loads this launcher. The
sandbox receives only an immutable RunTaskSpec, never the host's identity.
"""

from re import fullmatch

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client
from temporalio.worker import Worker

from agent_runtime import FixtureRunner
from buddy.artifact_service import ArtifactService
from buddy.model_gateway.fixture import FixtureModel
from buddy.model_gateway.service import ModelGateway
from buddy.workflows.activities import GoalActivities
from buddy.workflows.runtime import ManagedSandbox, RuntimeDispatch
from buddy.workflows.worker import build_worker
from common.runtime_fixture import RunTaskSpec, SandboxReport
from integrations.github.reconcile import GitReadback


class _LaunchOnly:
    """Expose no cleanup, build, probe or engine operations to the runner."""

    def __init__(self, sandbox: ManagedSandbox):
        self.image_digest = sandbox.image_digest
        self._launch = sandbox.run

    async def run(self, spec: RunTaskSpec) -> SandboxReport:
        return await self._launch(spec)


async def build_fixture_worker(
    client: Client,
    engine: AsyncEngine,
    sandbox: ManagedSandbox,
    *,
    task_queue: str,
    artifacts: ArtifactService | None = None,
    github: GitReadback | None = None,
    require_plan_claims: bool = True,
) -> Worker:
    """Opt-in factory, never registered on the default goal or executor queue.

    Like the service worker it requires durable plan-generation claims (migration
    0021). Only historical phase fixtures on older schemas may opt out.
    """
    if (
        not fullmatch(r"127\.0\.0\.1:[1-9][0-9]{0,4}", client.service_client.config.target_host)
        or engine.url.host != "127.0.0.1"
        or engine.url.username != "buddy_workflow_worker"
        or not fullmatch(r"p06-fixture-[a-zA-Z0-9-]{1,80}", task_queue)
    ):
        raise RuntimeError("LOCAL_FIXTURE_WORKER_REQUIRED")
    async with engine.connect() as conn:
        if github is not None and (
            type(github) is not GitReadback
            or artifacts is None
            or artifacts.backend_mode != "managed_key"
            or not await conn.scalar(
                text("SELECT to_regclass('goals.github_publish_requirements') IS NOT NULL")
            )
        ):
            raise RuntimeError("LOCAL_GITHUB_FIXTURE_REQUIRED")
        if artifacts is not None and (
            artifacts.engine is not engine
            or not await conn.scalar(
                text("""
                SELECT to_regclass('goals.context_requirements') IS NOT NULL
                    AND to_regclass('plans.context_bindings') IS NOT NULL
                    AND to_regclass('artifacts.links') IS NOT NULL
            """)
            )
        ):
            raise RuntimeError("LOCAL_ARTIFACT_BACKEND_REQUIRED")
        if not await conn.scalar(
            text("""
                SELECT current_user = 'buddy_workflow_worker'
                   AND to_regclass('tasks.runtime_specs') IS NOT NULL
                   AND to_regclass('tasks.runtime_evidence') IS NOT NULL
            """)
        ):
            raise RuntimeError("FIXTURE_WORKER_NOT_READY")
    if github is not None:
        await github.check()
    await sandbox.reap()
    runner = FixtureRunner(_LaunchOnly(sandbox), FixtureModel(ModelGateway(engine)))
    runtime = RuntimeDispatch(runner, sandbox)
    return build_worker(
        client,
        GoalActivities(
            engine,
            runtime=runtime,
            artifacts=artifacts,
            github=github,
            require_plan_claims=require_plan_claims,
        ),
        task_queue=task_queue,
    )
