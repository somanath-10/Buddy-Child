"""Synthetic phone push only."""

from sqlalchemy.ext.asyncio import AsyncEngine

from integrations.notification_fixture import FakeNotificationChannel


class FakePhonePush(FakeNotificationChannel):
    def __init__(self, engine: AsyncEngine) -> None:
        super().__init__(engine, "phone_push")
