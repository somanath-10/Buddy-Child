"""SQL-only shadow observation ports. Never read plans or operational state."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from common.experience import canonical


@dataclass(frozen=True, slots=True)
class ObservationJob:
    context_id: str
    fence: UUID
    request: dict[str, Any]


class ObservationStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def claim(self) -> ObservationJob | None:
        async with self._engine.begin() as conn:
            result = await conn.execute(text("SELECT * FROM shadow.claim_context()"))
            row = result.mappings().one_or_none()
            if row is None:
                return None
            context_id, fence, request = row["context_id"], row["fence"], row["request"]
            if not (
                isinstance(context_id, str)
                and isinstance(fence, UUID)
                and isinstance(request, dict)
            ):
                raise RuntimeError("INVALID_SHADOW_CLAIM")
            return ObservationJob(context_id, fence, request)

    async def complete(
        self,
        job: ObservationJob,
        status: str,
        observation: dict[str, Any] | None,
        latency_ms: int,
        snapshot_available_at: datetime | None,
    ) -> bool:
        async with self._engine.begin() as conn:
            return (
                await conn.scalar(
                    text("""
                        SELECT shadow.complete_context(
                            :context_id,:fence,:status,CAST(:observation AS jsonb),
                            :latency_ms,:snapshot_available_at
                        )
                    """),
                    {
                        "context_id": job.context_id,
                        "fence": job.fence,
                        "status": status,
                        "observation": canonical(observation).decode("utf-8")
                        if observation is not None
                        else None,
                        "latency_ms": latency_ms,
                        "snapshot_available_at": snapshot_available_at,
                    },
                )
                is True
            )
