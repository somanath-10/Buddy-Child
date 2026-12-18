"""Fixture-only effect port, with no network recipient or transport capability."""

from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

type Channel = Literal["phone_push", "messaging"]
type DispatchResult = Literal["SENT", "STALE_RECIPIENT", "STALE_SUBJECT", "REFUSED"]


class FakeNotificationChannel:
    """An isolated PostgreSQL receipt simulates an idempotent provider."""

    def __init__(self, engine: AsyncEngine, channel: Channel) -> None:
        self._engine, self._channel = engine, channel

    async def dispatch(self, delivery_id: UUID, fence: UUID, channel: Channel) -> DispatchResult:
        # No caller can specify an arbitrary recipient, message, template, or URL.
        # The database rederives the channel and scope from the leased ID.
        if channel != self._channel:
            return "REFUSED"
        async with self._engine.begin() as connection:
            result = await connection.scalar(
                text("SELECT notifier.fake_dispatch(:delivery,:fence)"),
                {"delivery": delivery_id, "fence": fence},
            )
        if result == "SENT":
            return "SENT"
        if result == "STALE_RECIPIENT":
            return "STALE_RECIPIENT"
        if result == "STALE_SUBJECT":
            return "STALE_SUBJECT"
        return "REFUSED"
