"""Permanently erase text whose retention deadline has passed. Reports counts only."""

import argparse
import asyncio
import json
import logging
import re
import signal
from collections.abc import Mapping

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from buddy.gateway.failures import sqlstate
from buddy.gateway.settings import Settings
from common.database import DatabaseSettings

_LOG = logging.getLogger("buddy.retention")
_SERVICE = "buddy_retention_service"
BATCH = 100
MAX_BATCHES = 50
POLL_SECONDS = 3600.0
RETRY_SECONDS = 30.0
ERASE_RETRY_SECONDS = (1.0, 3.0)
# Memory facts are not included: the owner approved inbox and conversation text only.
# Each function owns its predicate, uses the database clock and commits one batch.
_JOBS = {
    "inbox_messages": "inbox.redact_expired_text",
}
# Conversations have no deadline. These run only when the owner asks, never on the schedule.
_ON_REQUEST = {
    "messages": "conversation.erase_messages",
    "drafts": "conversation.erase_drafts",
}


class SweepIncomplete(Exception):
    """At least one job failed. The other jobs still ran."""


class RetentionWorker:
    def __init__(self, engine: AsyncEngine, *, batch: int = BATCH) -> None:
        self._engine = engine
        self._batch = batch

    async def _drain(self, function: str) -> tuple[int, bool]:
        """Returns the erased count and whether more work may remain."""
        total = 0
        for _ in range(MAX_BATCHES):
            async with self._engine.begin() as conn:
                count = await conn.scalar(
                    text(f"SELECT {function}(:limit)"), {"limit": self._batch}
                )
            if type(count) is not int or not 0 <= count <= self._batch:
                raise RuntimeError("RETENTION_COUNT_INVARIANT")
            total += count
            if count < self._batch:
                return total, False
        return total, True

    async def sweep(self) -> tuple[Mapping[str, int], bool]:
        erased: dict[str, int] = {}
        more = failed = False
        for name, function in _JOBS.items():
            try:
                erased[name], remaining = await self._drain(function)
                more = more or remaining
            except (SQLAlchemyError, OSError, TimeoutError) as error:
                failed = True
                _report(
                    logging.ERROR,
                    "expired_text_cleanup_failed",
                    job=name,
                    error=type(error).__name__,
                    sqlstate=sqlstate(error) if isinstance(error, SQLAlchemyError) else None,
                )
        if any(erased.values()):
            _report(logging.INFO, "expired_text_erased", **erased)
        if failed:
            raise SweepIncomplete
        return erased, more

    async def conversations(self, *, apply: bool) -> dict[str, int]:
        """Count, or permanently erase, all conversation text except committed drafts."""
        if not apply:
            async with self._engine.connect() as conn:
                row = (await conn.execute(text("SELECT * FROM conversation.erasable_text()"))).one()
            return {"messages": row.messages, "drafts": row.drafts}
        erased = dict.fromkeys(_ON_REQUEST, 0)
        for wait in (*ERASE_RETRY_SECONDS, None):
            for name, function in _ON_REQUEST.items():
                more = True
                while more:
                    count, more = await self._drain(function)
                    erased[name] += count
            # A batch skips rows in use, so only a recount proves that nothing is left.
            left = await self.conversations(apply=False)
            if not any(left.values()):
                _report(logging.INFO, "conversation_text_erased", **erased)
                return erased
            if wait is not None:
                await asyncio.sleep(wait)
        _report(logging.ERROR, "conversation_text_remains", **left)
        raise SweepIncomplete

    async def run(self, stop: asyncio.Event) -> None:
        failures = 0
        while not stop.is_set():
            try:
                _, more = await self.sweep()
                failures = 0
                delay = 1.0 if more else POLL_SECONDS
            except SweepIncomplete:
                delay = min(POLL_SECONDS, RETRY_SECONDS * 2 ** min(failures, 10))
                failures += 1
            try:
                async with asyncio.timeout(delay):
                    await stop.wait()
            except TimeoutError:
                pass


def _report(level: int, event: str, **fields: str | int | None) -> None:
    _LOG.log(level, json.dumps({"event": event, **fields}, sort_keys=True))


def _configured_engine() -> AsyncEngine:
    Settings()  # Local dev/test only.
    database = DatabaseSettings()
    password = database.password.get_secret_value() if database.password else ""
    if (
        database.user != _SERVICE
        or database.host not in {"127.0.0.1", "db"}
        or not re.fullmatch(r"[0-9a-f]{64}", password)
    ):
        raise ValueError("RETENTION_LOCAL_IDENTITY_REQUIRED")
    return create_async_engine(
        database.url(),
        hide_parameters=True,
        pool_size=1,
        max_overflow=0,
        pool_timeout=2,
        pool_pre_ping=True,
        connect_args={
            "connect_timeout": 2,
            "options": "-c statement_timeout=10000 -c lock_timeout=1000",
        },
    )


async def _check(engine: AsyncEngine) -> None:
    async with asyncio.timeout(3), engine.connect() as conn:
        ready = await conn.scalar(
            text("""
            SELECT current_user = :role AND bool_and(has_function_privilege(job, 'EXECUTE'))
            FROM unnest(CAST(:jobs AS text[])) AS job
            """),
            {
                "role": _SERVICE,
                "jobs": [
                    f"{function}(integer)" for function in (*_JOBS.values(), *_ON_REQUEST.values())
                ],
            },
        )
    if ready is not True:
        raise RuntimeError("RETENTION_ROLE_NOT_READY")


async def _run(*, check: bool, once: bool, conversations: bool, apply: bool) -> None:
    engine = _configured_engine()
    try:
        await _check(engine)
        if check:
            return
        worker = RetentionWorker(engine)
        if conversations:
            counts = await worker.conversations(apply=apply)
            print(json.dumps({**counts, "erased": apply}, sort_keys=True))
            return
        if once:
            erased, more = await worker.sweep()
            print(json.dumps({**erased, "more_due": more}, sort_keys=True))
            return
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await worker.run(stop)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify the role and exit")
    mode.add_argument("--once", action="store_true", help="run one sweep and exit")
    mode.add_argument(
        "--erase-conversations",
        action="store_true",
        help="count all conversation text except committed drafts; add --apply to erase it",
    )
    parser.add_argument("--apply", action="store_true", help="permanently erase, with no undo")
    args = parser.parse_args()
    if args.apply and not args.erase_conversations:
        parser.error("--apply is only for --erase-conversations")
    # Only this module's counts are logged at INFO; database libraries stay at WARNING.
    logging.basicConfig()
    _LOG.setLevel(logging.INFO)
    try:
        asyncio.run(
            _run(
                check=args.check,
                once=args.once,
                conversations=args.erase_conversations,
                apply=args.apply,
            )
        )
    except (SQLAlchemyError, OSError, TimeoutError, ValueError, RuntimeError, SweepIncomplete):
        raise SystemExit("expired text cleanup unavailable") from None


if __name__ == "__main__":
    main()
