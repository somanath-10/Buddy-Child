"""Private, non-authoritative delivery worker for synthetic owner notifications."""

import argparse
import asyncio
import logging
import os
import re
import signal
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from buddy.gateway.settings import Settings
from common.database import DatabaseSettings
from integrations.messaging import FakeMessagingNotification
from integrations.notification_fixture import Channel, DispatchResult
from integrations.push import FakePhonePush

type Priority = Literal["P0", "P1"]
type Finish = Literal["SENT", "RETRY", "STALE_RECIPIENT", "STALE_SUBJECT"]
_LOG = logging.getLogger(__name__)
_SERVICE = "buddy_notifier_service"
_FAKE = "buddy_notifier_fake"
_TOKEN = re.compile(r"[0-9a-f]{64}")
_TEMPLATES = {"owner_question", "action_approval", "goal_completed", "goal_failed"}
_IDLE_POLL_MAX = 0.4


class Adapter(Protocol):
    async def dispatch(
        self, delivery_id: UUID, fence: UUID, channel: Channel
    ) -> DispatchResult: ...


@dataclass(frozen=True, slots=True)
class Claimed:
    delivery_id: UUID
    notification_id: UUID
    channel: Channel
    channel_ref: UUID
    template_id: str
    subject_ref: UUID
    fence: UUID
    attempt: int


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    delivery_id: UUID
    attempt: int
    state: str


class NotifierWorker:
    def __init__(self, engine: AsyncEngine, *, push: Adapter, messaging: Adapter) -> None:
        self._engine = engine
        self._channels: dict[Channel, Adapter] = {"phone_push": push, "messaging": messaging}

    async def claim(self, priority: Priority) -> Claimed | None:
        if priority not in ("P0", "P1"):
            raise ValueError("NOTIFIER_PRIORITY")
        async with asyncio.timeout(0.5), self._engine.begin() as conn:
            row = (
                await conn.execute(
                    text("SELECT * FROM notifier.claim_delivery(:priority)"), {"priority": priority}
                )
            ).one_or_none()
        if row is None:
            return None
        delivery, notice, channel, registration, template, subject, fence, attempt = tuple(row)
        if (
            not all(
                type(value) is UUID for value in (delivery, notice, registration, subject, fence)
            )
            or channel not in self._channels
            or template not in _TEMPLATES
            or type(attempt) is not int
            or not 1 <= attempt <= 3
        ):
            raise RuntimeError("NOTIFIER_CLAIM_INVARIANT")
        return Claimed(delivery, notice, channel, registration, template, subject, fence, attempt)

    async def finish(self, item: Claimed, outcome: Finish) -> DeliveryResult:
        async with asyncio.timeout(0.5), self._engine.begin() as conn:
            state = await conn.scalar(
                text("SELECT notifier.finish_delivery(:delivery,:fence,:result)"),
                {"delivery": item.delivery_id, "fence": item.fence, "result": outcome},
            )
        if state not in ("SENT", "RETRY_WAIT", "FAILED", "REFUSED"):
            raise RuntimeError("NOTIFIER_FINISH_INVARIANT")
        return DeliveryResult(item.delivery_id, item.attempt, state)

    async def once(self, priority: Priority) -> DeliveryResult | None:
        item = await self.claim(priority)
        if item is None:
            return None
        outcome: Finish
        try:
            async with asyncio.timeout(0.5):
                result = await self._channels[item.channel].dispatch(
                    item.delivery_id, item.fence, item.channel
                )
            if result == "SENT":
                outcome = "SENT"
            elif result == "STALE_RECIPIENT":
                outcome = "STALE_RECIPIENT"
            elif result == "STALE_SUBJECT":
                # A stale subject is not a reason to retry a protected reply.
                outcome = "STALE_SUBJECT"
            else:
                # REFUSED: this worker no longer holds a usable lease (lost fence or
                # channel mismatch). Recording a reason would be false; the database
                # lease and attempt limit settle the delivery instead.
                _LOG.warning("synthetic_notifier_dispatch_refused lane_attempt=%s", item.attempt)
                return DeliveryResult(item.delivery_id, item.attempt, "REFUSED")
        except (SQLAlchemyError, OSError, TimeoutError):
            # Retries are restricted to these exact fixture adapters, which
            # deduplicate both a definite outage and a lost response via delivery_id.
            outcome = "RETRY"
        return await self.finish(item, outcome)

    async def _lane(self, priority: Priority, stop: asyncio.Event) -> None:
        failures = idle = 0
        while not stop.is_set():
            try:
                if await self.once(priority) is not None:
                    failures = idle = 0
                    continue
                idle += 1
            except (SQLAlchemyError, OSError, TimeoutError):
                failures += 1
                if failures & (failures - 1) == 0:
                    _LOG.warning("synthetic_notifier_lane_delayed lane=%s", priority)
            # No scheduling or waits are shared with the goal workflow. P0 and
            # P1 each get one reserved slot; P2 never enters a fake provider.
            # An idle lane backs off to _IDLE_POLL_MAX instead of polling at 20/s.
            delay = (
                min(1.0, 0.05 * (2 ** min(failures, 5)))
                if failures
                else min(_IDLE_POLL_MAX, 0.05 * (2 ** min(idle - 1, 3)))
            )
            try:
                async with asyncio.timeout(delay):
                    await stop.wait()
            except TimeoutError:
                pass

    async def run(self, stop: asyncio.Event) -> None:
        try:
            async with asyncio.TaskGroup() as lanes:
                lanes.create_task(self._lane("P0", stop))
                lanes.create_task(self._lane("P1", stop))
        except ExceptionGroup as group:
            # An unexpected lane failure (for example a claim invariant) cancels the
            # other lane; surface the cause itself so callers and main() see the
            # documented exception types instead of an ExceptionGroup.
            first = group.exceptions[0]
            _LOG.error("synthetic_notifier_lane_failed error=%s", type(first).__name__)
            raise first from None


def _configured_engines() -> tuple[AsyncEngine, AsyncEngine]:
    Settings()  # Local dev/test with only scoped fake adapters.
    service = DatabaseSettings()
    fake_password = os.getenv("BUDDY_NOTIFIER_FAKE_PASSWORD", "")
    service_password = service.password.get_secret_value() if service.password else ""
    if (
        service.user != _SERVICE
        or service.host not in {"127.0.0.1", "db"}
        or os.getenv("BUDDY_NOTIFIER_MODE", "synthetic") != "synthetic"
        or not _TOKEN.fullmatch(fake_password)
        or not _TOKEN.fullmatch(service_password)
        or fake_password == service_password
    ):
        raise ValueError("NOTIFIER_LOCAL_IDENTITY_REQUIRED")
    fake = service.model_copy(update={"user": _FAKE, "password": SecretStr(fake_password)})
    # Both reserved lanes can reach an independent service and fixture effect
    # connection, with bounded deadlines per transaction.
    return _engine(service), _engine(fake)


def _engine(database: DatabaseSettings) -> AsyncEngine:
    return create_async_engine(
        database.url(),
        hide_parameters=True,
        pool_size=2,
        max_overflow=0,
        pool_timeout=0.3,
        connect_args={
            "connect_timeout": 2,
            "options": "-c statement_timeout=400 -c lock_timeout=150",
        },
    )


async def _run(check: bool) -> None:
    service, fake = _configured_engines()
    try:
        for engine, role in ((service, _SERVICE), (fake, _FAKE)):
            async with asyncio.timeout(2), engine.connect() as connection:
                if await connection.scalar(text("SELECT current_user")) != role:
                    raise RuntimeError("NOTIFIER_WRONG_CONNECTION_ROLE")
        if check:
            return
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await NotifierWorker(
            service, push=FakePhonePush(fake), messaging=FakeMessagingNotification(fake)
        ).run(stop)
    finally:
        await asyncio.gather(service.dispose(), fake.dispose())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    try:
        asyncio.run(_run(parser.parse_args().check))
    except (SQLAlchemyError, OSError, TimeoutError, ValueError, RuntimeError):
        raise SystemExit("synthetic notifier unavailable") from None


if __name__ == "__main__":
    main()
