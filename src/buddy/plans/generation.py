"""Workflow-only receipts. Never store raw prompts, provider replies, or owner data."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from temporalio.exceptions import ApplicationError

from buddy.plans.validation import PlanContext

# Far longer than any bounded model call, so a live worker is never overtaken.
CLAIM_LEASE_SECONDS = 600
MAX_GENERATIONS = 2
# No model call was dispatched. A busy slot says nothing about the plan.
_NOT_DISPATCHED = frozenset({"MODEL_CAPACITY_BUSY"})
# Dispatched and already charged. One more bounded generation is allowed.
# An expired reservation means the call outlived its ledger slot: a lost-time
# fault like a timeout, never a verdict on the plan.
_PROVIDER_FAULT = frozenset({"MODEL_TIMEOUT", "MODEL_RATE_LIMITED", "MODEL_RESERVATION_EXPIRED"})
# Model faults that say nothing about the plan. A caller may ask again later.
PASSING_FAULTS = _NOT_DISPATCHED | _PROVIDER_FAULT
_SETTLE_RETRY = (0.25, 0.5, 1.0, None)


@dataclass(slots=True)
class GenerationClaim:
    project_id: UUID
    context: PlanContext
    input_digest: str
    # Set on a schema with recoverable claims; fences a worker that was overtaken.
    generation: int | None = field(default=None, init=False)

    def _key(self) -> dict[str, object]:
        return {
            "project": self.project_id,
            "goal": self.context.goal_id,
            "revision": self.context.revision,
            "digest": self.input_digest,
        }

    async def acquire(
        self, conn: AsyncConnection, shadow_as_of: datetime | None, *, recoverable: bool = False
    ) -> "GenerationReceipt | None":
        """None means caller owns the claim after commit; a receipt never grants inference."""
        self.generation = 1 if recoverable else None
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
        if recoverable and receipt.canonical_plan is None and receipt.failure_code is None:
            return await self._take_over(conn, shadow_as_of, receipt.shadow_as_of)
        return GenerationReceipt(receipt.shadow_as_of, receipt.canonical_plan, receipt.failure_code)

    async def _take_over(
        self, conn: AsyncConnection, shadow_as_of: datetime | None, stored: datetime | None
    ) -> "GenerationReceipt | None":
        """Recover an abandoned claim. The caller holds the goal lock."""
        row = (
            await conn.execute(
                text("""
                    SELECT generation_no,
                        claimed_at < clock_timestamp()-make_interval(secs=>:lease) AS expired
                    FROM plans.generation_claims WHERE goal_id=:goal AND revision=:revision
                """),
                {**self._key(), "lease": CLAIM_LEASE_SECONDS},
            )
        ).one()
        if not row.expired:
            return GenerationReceipt(stored, None, None)
        if row.generation_no >= MAX_GENERATIONS:
            return GenerationReceipt(stored, None, "PLAN_GENERATION_UNCONFIRMED")
        self.generation = await conn.scalar(
            text("""
                UPDATE plans.generation_claims SET generation_no=generation_no+1,
                    claimed_at=clock_timestamp(),shadow_as_of=:shadow_as_of
                WHERE goal_id=:goal AND revision=:revision AND generation_no=:prior
                    AND canonical_plan IS NULL AND failure_code IS NULL
                RETURNING generation_no
            """),
            {**self._key(), "shadow_as_of": shadow_as_of, "prior": row.generation_no},
        )
        # The locked goal excludes other workers, but never infer on a lost update.
        return None if self.generation else GenerationReceipt(stored, None, None)

    async def defer(self, engine: AsyncEngine, code: str) -> bool:
        """Hand the claim back after a passing fault. False means settle it as failed."""
        if self.generation is None or not (
            code in _NOT_DISPATCHED
            or (code in _PROVIDER_FAULT and self.generation < MAX_GENERATIONS)
        ):
            return False
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("""
                        UPDATE plans.generation_claims
                        SET claimed_at='-infinity',generation_no=generation_no-:refund
                        WHERE goal_id=:goal AND revision=:revision AND input_digest=:digest
                            AND generation_no=:generation
                            AND canonical_plan IS NULL AND failure_code IS NULL
                    """),
                    {
                        **self._key(),
                        "refund": int(code in _NOT_DISPATCHED),
                        "generation": self.generation,
                    },
                )
        except SQLAlchemyError:
            # Still claimed. The lease returns it later without another action.
            pass
        return True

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
        # A model result is too costly to drop on one short storage fault. An
        # uncertain commit is confirmed by reading this same receipt back.
        for delay in _SETTLE_RETRY:
            try:
                async with engine.begin() as conn:
                    if await self._store(conn, canonical_plan, failure_code):
                        return
            except SQLAlchemyError:
                if delay is None:
                    raise ApplicationError(
                        "PLAN_GENERATION_STORAGE_UNAVAILABLE", type="TRANSIENT"
                    ) from None
                await asyncio.sleep(delay)
                continue
            raise ApplicationError(
                "PLAN_GENERATION_RECEIPT_LOST", type="UNCERTAIN", non_retryable=True
            )

    async def _store(
        self, conn: AsyncConnection, canonical: str | None, failure: str | None
    ) -> bool:
        fence = "" if self.generation is None else "AND generation_no=:generation"
        values = {
            **self._key(),
            "canonical": canonical,
            "failure": failure,
            "generation": self.generation,
        }
        if await conn.scalar(
            text(f"""
                UPDATE plans.generation_claims
                SET canonical_plan=:canonical, failure_code=:failure
                WHERE project_id=:project AND goal_id=:goal AND revision=:revision
                    AND input_digest=:digest AND canonical_plan IS NULL AND failure_code IS NULL
                    {fence}
                RETURNING revision
            """),
            values,
        ):
            return True
        return bool(
            await conn.scalar(
                text(f"""
                    SELECT 1 FROM plans.generation_claims
                    WHERE project_id=:project AND goal_id=:goal AND revision=:revision
                        AND input_digest=:digest
                        AND canonical_plan IS NOT DISTINCT FROM CAST(:canonical AS text)
                        AND failure_code IS NOT DISTINCT FROM CAST(:failure AS text)
                        {fence}
                """),
                values,
            )
        )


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


async def plan_claims_recoverable(conn: AsyncConnection) -> bool:
    """Schemas before 0023 keep the older rule: an unknown claim is never retaken."""
    return bool(
        await conn.scalar(
            text("""
                SELECT EXISTS (SELECT FROM pg_attribute
                    WHERE attrelid=to_regclass('plans.generation_claims')
                        AND attname='generation_no' AND NOT attisdropped)
            """)
        )
    )
