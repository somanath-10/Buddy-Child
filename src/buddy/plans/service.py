from datetime import datetime
from re import fullmatch
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.model_gateway.routing import Caller
from buddy.model_gateway.service import GatewayError, ModelGateway
from buddy.plans.validation import (
    PlanContext,
    PlanRejected,
    ValidatedPlan,
    canonical_json,
    validate_plan,
)


def planning_prompt(context: PlanContext, context_digest: str | None) -> str:
    if context_digest is not None and not fullmatch("[0-9a-f]{64}", context_digest):
        raise PlanRejected("INVALID_CONTEXT_REF")
    return canonical_json(
        {
            "goal_id": str(context.goal_id),
            "revision": context.revision,
            "target_ref": context.target_ref,
            # Only a fingerprint. Retrieved data never becomes an instruction.
            **({"context_digest": context_digest} if context_digest is not None else {}),
            "required_predicates": context.required_predicates,
            "scope_digest": context.scope_digest,
            "registry_manifest_id": context.registry_manifest_id,
            "strategy_catalog_version": context.strategy_catalog_version,
            "criteria_version": context.criteria_version,
        }
    )


class Planner:
    def __init__(
        self,
        engine: AsyncEngine,
        *,
        gateway: ModelGateway | None = None,
        capture_shadow: bool = False,
    ) -> None:
        self.capture_shadow = capture_shadow
        self.gateway = gateway if gateway is not None else ModelGateway(engine)

    async def generate(
        self,
        *,
        project_id: UUID,
        goal_id: UUID,
        revision: int,
        target_ref: str,
        context_digest: str | None = None,
        shadow_as_of: datetime | None = None,
        required_predicates: tuple[str, ...] = ("manifest_present", "artifact_hash_verified"),
    ) -> ValidatedPlan:
        context = PlanContext(goal_id, revision, target_ref, required_predicates)
        prompt = planning_prompt(context, context_digest)
        last_rejection: str | None = None

        def validate(proposed: object) -> ValidatedPlan:
            nonlocal last_rejection
            try:
                return validate_plan(
                    proposed,
                    context,
                    capture_shadow=self.capture_shadow and shadow_as_of is not None,
                    shadow_as_of=shadow_as_of,
                )
            except PlanRejected as error:
                last_rejection = error.code
                raise

        try:
            return await self.gateway.generate(
                purpose="plan",
                caller=Caller("planner", "planner", "1"),
                project_id=project_id,
                scope_id=goal_id,
                policy="synthetic",
                owner_text=prompt,
                validate=validate,
            )
        except GatewayError as error:
            if error.code == "MODEL_OUTPUT_INVALID" and last_rejection is not None:
                raise PlanRejected(last_rejection) from None
            raise PlanRejected(error.code) from None
