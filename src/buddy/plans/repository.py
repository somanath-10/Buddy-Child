from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.context.service import PlanningContext
from buddy.plans.validation import PlanRejected, ValidatedPlan, canonical_json
from buddy.tasks.repository import TaskRepository


class PlanRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def append(self, project_id: UUID, goal_id: UUID, plan: ValidatedPlan) -> None:
        payload = plan.payload
        if (
            payload["goal_id"] != str(goal_id)
            or sha256(plan.canonical.encode()).hexdigest() != plan.plan_hash
        ):
            raise PlanRejected("PLAN_SCOPE_MISMATCH")
        # The gateway may not update goals. Serialize publications without granting
        # it UPDATE for SELECT FOR UPDATE; the advisory lock lasts until commit.
        await self.connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
            {"scope": f"plan:{project_id}:{goal_id}"},
        )
        prior = (
            await self.connection.execute(
                text("""
                SELECT revision, scope_digest, criteria_version FROM plans.plan_revisions
                WHERE project_id=:project AND goal_id=:goal ORDER BY revision DESC LIMIT 1
                """),
                {"project": project_id, "goal": goal_id},
            )
        ).one_or_none()
        if payload["revision"] != (1 if prior is None else prior.revision + 1):
            raise PlanRejected("PLAN_REVISION_CONFLICT")
        if prior is not None and (
            prior.scope_digest != payload["scope_digest"]
            or prior.criteria_version != payload["criteria_version"]
        ):
            raise PlanRejected("PLAN_SCOPE_MISMATCH")
        params = {
            "project": project_id,
            "goal": goal_id,
            "revision": payload["revision"],
            "hash": plan.plan_hash,
            "digest": payload["scope_digest"],
            "manifest": payload["registry_manifest_id"],
            "catalog": payload["strategy_catalog_version"],
            "criteria": payload["criteria_version"],
            "payload": plan.canonical,
        }
        await self.connection.execute(
            text("""
            INSERT INTO plans.plan_revisions (
                project_id, goal_id, revision, plan_hash, scope_digest, registry_manifest_id,
                strategy_catalog_version, criteria_version, status, payload
            ) VALUES (
                :project, :goal, :revision, :hash, :digest, :manifest, :catalog,
                :criteria, 'VALIDATED', CAST(:payload AS jsonb)
            )
        """),
            params,
        )
        await TaskRepository(self.connection).append_plan(project_id, goal_id, plan)

    async def bind_context(
        self,
        project_id: UUID,
        goal_id: UUID,
        revision: int,
        actor_id: UUID,
        plan_hash: str,
        context: PlanningContext,
        *,
        publish: bool = False,
    ) -> None:
        """One immutable binding per plan, checked again before each dispatch and result."""
        args = {
            "project": project_id,
            "goal": goal_id,
            "revision": revision,
            "actor": actor_id,
            "plan_hash": plan_hash,
            "digest": context.digest,
            "refs": canonical_json(context.refs),
        }
        if publish:
            await self.connection.execute(
                text("""
                    INSERT INTO plans.context_bindings
                        (project_id,goal_id,revision,actor_id,plan_hash,context_digest,refs)
                    VALUES (:project,:goal,:revision,:actor,:plan_hash,:digest,CAST(:refs AS jsonb))
                """),
                args,
            )
        elif not await self.connection.scalar(
            text("""
                SELECT 1 FROM plans.context_bindings
                WHERE project_id=:project AND goal_id=:goal AND revision=:revision
                    AND actor_id=:actor AND plan_hash=:plan_hash
                    AND context_digest=:digest AND refs=CAST(:refs AS jsonb)
            """),
            args,
        ):
            raise PlanRejected("STALE_PLANNING_CONTEXT")

    async def latest(self, project_id: UUID, goal_id: UUID) -> dict[str, Any] | None:
        row = (
            (
                await self.connection.execute(
                    text("""
            SELECT revision, plan_hash, status, payload FROM plans.plan_revisions
            WHERE project_id=:project AND goal_id=:goal ORDER BY revision DESC LIMIT 1
        """),
                    {"project": project_id, "goal": goal_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row is not None else None
