"""Only allowlisted IDs, evidence references and predicates reach the owner."""

from collections.abc import Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.conversation.routes import missing
from buddy.conversation.schemas import StrictDTO
from buddy.conversation.service import require_owner
from buddy.gateway.errors import ErrorBody
from buddy.goals.repository import GoalsRepository
from buddy.identity.repository import ScopeDenied
from common.actor import Actor

type Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
type EvidenceRef = Annotated[
    str,
    Field(pattern=r"^(?:(?:attempt|result|artifact|reused):[a-f0-9-]{36}|digest:[a-f0-9]{64})$"),
]


class VerifiedOutcome(StrictDTO):
    schema_version: Literal[2]
    outcome_id: UUID
    project_id: UUID
    goal_id: UUID
    task_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")]
    logical_work_id: UUID
    selection_id: UUID
    final_attempt_id: UUID
    verification_rule_version: Annotated[int, Field(ge=1, le=100)]
    evidence_refs: Annotated[list[EvidenceRef], Field(min_length=1, max_length=30)]
    verified_at: AwareDatetime
    reused_artifact: bool
    learning_eligible: bool
    label: Literal["success", "failure", "unknown", "denied", "cancelled", "excluded"]
    test_passed: bool | None
    criteria_passed: bool | None
    security_passed: bool | None
    exclusion_reason: Literal[
        "none", "not_executed", "reused_artifact", "ineligible_provenance", "unsupported_context"
    ]


class ReceiptRef(StrictDTO):
    operation: Literal["github.publish_branch", "github.create_pull_request"]
    revision: Annotated[int, Field(ge=1, le=3)]
    action_id: UUID
    action_hash: Digest
    artifact_id: UUID
    receipt_digest: Digest


class GoalVerification(StrictDTO):
    goal_id: UUID
    status: Annotated[str, Field(pattern=r"^[A-Z_]{1,32}$")]
    outcomes: Annotated[list[VerifiedOutcome], Field(max_length=90)]
    receipts: Annotated[list[ReceiptRef], Field(max_length=6)]


def install_verification(
    router: APIRouter, engine: AsyncEngine, current_actor: Callable[..., object]
) -> None:
    @router.get("/goals/{goal_id}/verification", responses={422: {"model": ErrorBody}})
    async def verification(
        goal_id: UUID,
        project_id: UUID,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> GoalVerification:
        params = {"project": project_id, "actor": actor.id, "goal": goal_id}
        async with engine.begin() as conn:
            # Do not mix a stale goal snapshot with a later receipt or vice versa.
            await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            try:
                await require_owner(conn, actor, project_id)
            except ScopeDenied as error:
                raise missing() from error
            goal = await GoalsRepository(conn).get(project_id, actor.id, goal_id)
            if goal is None:
                raise missing()
            results = await conn.execute(
                text("""
                    SELECT schema_version,outcome_id,project_id,goal_id,task_id,logical_work_id,
                           selection_id,final_attempt_id,verification_rule_version,evidence_refs,
                           verified_at,reused_artifact,learning_eligible,label,test_passed,
                           criteria_passed,security_passed,exclusion_reason
                    FROM verification.owner_outcomes(:project,:actor,:goal)
                    WHERE goal_id=:goal AND project_id=:project
                    ORDER BY revision,task_id
                """),
                params,
            )
            receipts = await conn.execute(
                text("""
                    SELECT operation,revision,action_id,action_hash,artifact_id,receipt_digest
                    FROM verification.owner_receipts(:project,:actor,:goal)
                    ORDER BY revision,operation='github.create_pull_request'
                """),
                params,
            )
            return GoalVerification(
                goal_id=goal_id,
                status=goal.status,
                outcomes=[VerifiedOutcome.model_validate(dict(row)) for row in results.mappings()],
                receipts=[ReceiptRef.model_validate(dict(row)) for row in receipts.mappings()],
            )
