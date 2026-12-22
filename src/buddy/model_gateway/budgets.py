from os import getenv
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.model_gateway.routing import Caller, Profile, Purpose

MAX_PROVIDER_TIMEOUT_SECONDS = 30
# Beyond the whole gateway deadline, with a separate allowance for DB and process interruption.
_RESERVATION_MAX_AGE_SECONDS = MAX_PROVIDER_TIMEOUT_SECONDS * 4


def project_budget_from_env() -> int | None:
    """Trusted process setting, in the ledger's integer fake-model units."""
    raw = getenv("BUDDY_MODEL_PROJECT_BUDGET_MINOR")
    if raw is None or raw == "":
        return None
    # Restrict configuration to unsigned decimal integers representable by bigint.
    if not (raw.isascii() and raw.isdecimal() and len(raw) <= 19 and int(raw) < 2**63):
        raise ValueError("invalid BUDDY_MODEL_PROJECT_BUDGET_MINOR")
    return int(raw)


class BudgetDenied(Exception):
    """The scope or project budget cannot cover this reservation."""


class CapacityBusy(Exception):
    """The budget allows this call, but every in-flight slot is taken. Safe to retry."""


class UsageLedger:
    def __init__(
        self,
        engine: AsyncEngine,
        budget_minor: int,
        concurrency: int,
        *,
        project_budget: int | None = None,
    ) -> None:
        self.engine = engine
        self.budget_minor = budget_minor
        self.project_budget = project_budget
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
            # Keep the indexed, scope-only query when no project policy is configured.
            if self.project_budget is None:
                totals_query = """
                    SELECT COALESCE(sum(COALESCE(settled_minor, reserved_minor)),0), 0
                    FROM model_gateway.model_usage WHERE project_id = :project AND scope_id = :scope
                """
            else:
                totals_query = """
                    SELECT COALESCE(sum(COALESCE(settled_minor, reserved_minor))
                                      FILTER (WHERE scope_id = :scope),0),
                           COALESCE(sum(COALESCE(settled_minor, reserved_minor)),0)
                    FROM model_gateway.model_usage WHERE project_id = :project
                """
            scope_total, project_total = (
                await conn.execute(
                    text(totals_query),
                    {"project": project_id, "scope": scope_id},
                )
            ).one()
            affordable = scope_total + reserved <= self.budget_minor and (
                self.project_budget is None or project_total + reserved <= self.project_budget
            )
            admitted = affordable and active < self.concurrency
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
        if not affordable:
            raise BudgetDenied
        if not admitted:
            raise CapacityBusy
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
