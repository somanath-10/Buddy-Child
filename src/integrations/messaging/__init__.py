"""Synthetic outbound owner notification only; no inbound reply port."""

from sqlalchemy.ext.asyncio import AsyncEngine

from integrations.notification_fixture import FakeNotificationChannel


class FakeMessagingNotification(FakeNotificationChannel):
    def __init__(self, engine: AsyncEngine) -> None:
        super().__init__(engine, "messaging")
