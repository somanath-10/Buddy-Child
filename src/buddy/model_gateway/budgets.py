from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.model_gateway.routing import Caller, Profile, Purpose

MAX_PROVIDER_TIMEOUT_SECONDS = 30
# Beyond the whole gateway deadline, with a separate allowance for DB and process interruption.
_RESERVATION_MAX_AGE_SECONDS = MAX_PROVIDER_TIMEOUT_SECONDS * 4


class BudgetDenied(Exception):
    pass


class UsageLedger:
    def __init__(self, engine: AsyncEngine, budget_minor: int, concurrency: int) -> None:
        self.engine = engine
        self.budget_minor = budget_minor
        self.concurrency = concurrency

    async def reserve(
        self,
        project_id: UUID,
        scope_id: UUID,
        purpose: Purpose,
        caller: Caller,
        profile: Profile,
        reserved: int,
    ) -> UUID:
        reservation_id = uuid4()
        async with self.engine.begin() as conn:
            await conn.execute(text("SELECT pg_advisory_xact_lock(421502110)"))
            await conn.execute(
                text("""
                UPDATE model_gateway.model_usage SET result = 'usage_unknown'
                WHERE result = 'pending'
                    AND created_at <= statement_timestamp() - make_interval(secs => :max_age)
            """),
                {"max_age": _RESERVATION_MAX_AGE_SECONDS},
            )
            active = (
                await conn.execute(
                    text("""
                SELECT count(*) FROM model_gateway.model_usage WHERE result = 'pending'
            """)
                )
            ).scalar_one()
            total = (
                await conn.execute(
                    text("""
                SELECT COALESCE(sum(COALESCE(settled_minor, reserved_minor)),0)
                FROM model_gateway.model_usage WHERE project_id = :project AND scope_id = :scope
            """),
                    {"project": project_id, "scope": scope_id},
                )
            ).scalar_one()
            admitted = active < self.concurrency and total + reserved <= self.budget_minor
            if admitted:
                await conn.execute(
                    text("""
                    INSERT INTO model_gateway.model_usage (
                        id, project_id, scope_id, purpose, role, agent_id, agent_version,
                        profile_id, currency, reserved_minor, result, created_at
                    ) VALUES (
                        :id, :project, :scope, :purpose, :role, :agent, :version,
                        :profile, 'USD', :reserved, 'pending', statement_timestamp()
                    )
                """),
                    {
                        "id": reservation_id,
                        "project": project_id,
                        "scope": scope_id,
                        "purpose": purpose,
                        "role": caller.role,
                        "agent": caller.agent_id,
                        "version": caller.version,
                        "profile": profile.id,
                        "reserved": reserved,
                    },
                )
        # Commit conservative recovery even when this scope is out of budget.
        if not admitted:
            raise BudgetDenied
        return reservation_id

    async def settle(
        self,
        reservation_id: UUID,
        result: str,
        elapsed_ms: int,
        settled: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> bool:
        async with self.engine.begin() as conn:
            update = await conn.execute(
                text("""
                UPDATE model_gateway.model_usage
                SET result=:result, elapsed_ms=:elapsed, settled_minor=:settled,
                    input_tokens=:input, output_tokens=:output
                WHERE id=:id AND result='pending'
                    AND created_at > statement_timestamp() - make_interval(secs => :max_age)
                RETURNING id
            """),
                {
                    "id": reservation_id,
                    "result": result,
                    "elapsed": elapsed_ms,
                    "settled": settled,
                    "input": input_tokens,
                    "output": output_tokens,
                    "max_age": _RESERVATION_MAX_AGE_SECONDS,
                },
            )
            return update.scalar_one_or_none() is not None
