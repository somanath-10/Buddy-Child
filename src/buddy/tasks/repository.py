"""Task-owned persistence for validated plan publication."""

from dataclasses import asdict
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.plans.validation import PlanProposal, PlanRejected, ValidatedPlan, select_strategy


class TaskRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def append_plan(self, project_id: UUID, goal_id: UUID, plan: ValidatedPlan) -> None:
        proposal = PlanProposal.model_validate_json(plan.canonical)
        tasks = proposal.tasks
        # Selection data lives outside the serialized proposal. Recheck every
        # trusted pin rather than treating a matching proposal hash as authority.
        by_id = {item.task_id: item for item in plan.selections}
        if (
            proposal.goal_id != str(goal_id)
            or len(tasks) != len(plan.selections)
            or len(tasks) != len(by_id)
            or any(by_id.get(task.task_id) != select_strategy(task, proposal) for task in tasks)
        ):
            raise PlanRejected("PLAN_SELECTION_MISMATCH")
        base = {"project": project_id, "goal": goal_id, "revision": proposal.revision}
        await self.connection.execute(
            text("""
                INSERT INTO tasks.tasks (
                    project_id, goal_id, revision, task_id, capability_id, required
                ) VALUES (:project, :goal, :revision, :task, :capability, :required)
            """),
            [
                {
                    **base,
                    "task": task.task_id,
                    "capability": task.capability_id,
                    "required": task.required,
                }
                for task in tasks
            ],
        )
        edges = [
            {**base, "task": task.task_id, "dependency": dependency}
            for task in tasks
            for dependency in task.depends_on
        ]
        if edges:
            await self.connection.execute(
                text("""
                    INSERT INTO tasks.task_dependencies (
                        project_id, goal_id, revision, task_id, depends_on_task_id
                    ) VALUES (:project, :goal, :revision, :task, :dependency)
                """),
                edges,
            )

        await self.connection.execute(
            text("""
                INSERT INTO tasks.strategy_selections (
                    project_id, goal_id, revision, task_id, capability_id, strategy_id,
                    registry_manifest_id, strategy_catalog_version, logical_work_id,
                    selection_id, task_type, agent_id, agent_version, agent_major_version,
                    selector_version, strategy_version, verification_rule_version,
                    complexity, scope_digest, criteria_version
                ) VALUES (
                    :project, :goal, :revision, :task_id, :capability_id, :strategy_id,
                    :manifest, :catalog, :logical_work_id, :selection_id, :task_type,
                    :agent_id, :agent_version, :agent_major_version, :selector_version,
                    :strategy_version, :verification_rule_version, :complexity, :digest, :criteria
                )
            """),
            [
                {
                    **base,
                    **asdict(item),
                    "manifest": proposal.registry_manifest_id,
                    "catalog": proposal.strategy_catalog_version,
                    "digest": proposal.scope_digest,
                    "criteria": proposal.criteria_version,
                }
                for item in plan.selections
            ],
        )
