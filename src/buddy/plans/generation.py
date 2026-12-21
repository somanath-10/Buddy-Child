"""Workflow-only receipts. Never store raw prompts, provider replies, or owner data."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from temporalio.exceptions import ApplicationError

from buddy.plans.validation import PlanContext


@dataclass(frozen=True, slots=True)
class GenerationClaim:
    project_id: UUID
    context: PlanContext
    input_digest: str

    def _key(self) -> dict[str, object]:
        return {
            "project": self.project_id,
            "goal": self.context.goal_id,
            "revision": self.context.revision,
            "digest": self.input_digest,
        }

    async def acquire(
        self, conn: AsyncConnection, shadow_as_of: datetime | None
    ) -> "GenerationReceipt | None":
        """None means caller owns the claim after commit; a receipt never grants inference."""
        key = self._key()
        result = await conn.scalar(
            text("""
                INSERT INTO plans.generation_claims
                    (project_id,goal_id,revision,input_digest,shadow_as_of)
                VALUES (:project,:goal,:revision,:digest,:shadow_as_of)
                ON CONFLICT (goal_id,revision) DO NOTHING
                RETURNING revision
            """),
            {**key, "shadow_as_of": shadow_as_of},
        )
        if result is not None:
            return None
        receipt = (
            await conn.execute(
                text("""
                    SELECT input_digest,shadow_as_of,canonical_plan,failure_code
                    FROM plans.generation_claims
                    WHERE project_id=:project AND goal_id=:goal AND revision=:revision
                """),
                key,
            )
        ).one_or_none()
        if receipt is None or receipt.input_digest != self.input_digest:
            raise ApplicationError(
                "PLAN_GENERATION_INPUT_CHANGED", type="STALE_FENCE", non_retryable=True
            )
        return GenerationReceipt(receipt.shadow_as_of, receipt.canonical_plan, receipt.failure_code)

    async def settle(
        self,
        engine: AsyncEngine,
        *,
        canonical_plan: str | None = None,
        failure_code: str | None = None,
    ) -> None:
        if (canonical_plan is None) == (failure_code is None):
            raise ValueError("exactly one generation result is required")
        # Preserve a completed, validated candidate before attempting publication.
        # Uncertain transaction outcome is reconciled by reading this same receipt.
        try:
            async with engine.begin() as conn:
                changed = await conn.scalar(
                    text("""
                        UPDATE plans.generation_claims
                        SET canonical_plan=:canonical, failure_code=:failure
                        WHERE project_id=:project AND goal_id=:goal AND revision=:revision
                            AND input_digest=:digest
                            AND canonical_plan IS NULL AND failure_code IS NULL
                        RETURNING revision
                    """),
                    {**self._key(), "canonical": canonical_plan, "failure": failure_code},
                )
                if changed is None:
                    raise ApplicationError(
                        "PLAN_GENERATION_RECEIPT_LOST", type="UNCERTAIN", non_retryable=True
                    )
        except SQLAlchemyError:
            raise ApplicationError(
                "PLAN_GENERATION_STORAGE_UNAVAILABLE", type="TRANSIENT"
            ) from None


@dataclass(frozen=True, slots=True)
class GenerationReceipt:
    shadow_as_of: datetime | None
    canonical_plan: str | None
    failure_code: str | None


def generation_digest(prompt: str) -> str:
    return sha256(("buddy:workflow-plan:v1\0" + prompt).encode()).hexdigest()


async def plan_claims_available(conn: AsyncConnection) -> bool:
    return bool(
        await conn.scalar(text("SELECT to_regclass('plans.generation_claims') IS NOT NULL"))
    )
