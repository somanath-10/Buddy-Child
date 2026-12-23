"""Non-blocking bridge from committed plans to the separate shadow observer."""

import asyncio
import logging
from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.plans.validation import ShadowIntent

_LOG = logging.getLogger(__name__)
_REPORT_SECONDS = 60.0


class ShadowProducer:
    def __init__(self, engine: AsyncEngine, *, capacity: int = 64) -> None:
        if type(capacity) is not int or not 1 <= capacity <= 256:
            raise ValueError("invalid shadow queue capacity")
        self.engine = engine
        self.queue: asyncio.Queue[ShadowIntent] = asyncio.Queue(capacity)
        self.accepted = 0
        self.dropped = 0
        self._reported = (0, 0)

    def _drop(self) -> None:
        self.dropped += 1

    def offer(self, intents: Sequence[ShadowIntent]) -> None:
        """The workflow uses only put_nowait, never a connection or HTTP client."""
        for intent in intents:
            try:
                self.queue.put_nowait(intent)
            except asyncio.QueueFull:
                self._drop()

    async def once(self) -> bool:
        item = await self.queue.get()
        try:
            async with asyncio.timeout(0.2):
                async with self.engine.begin() as conn:
                    accepted = await conn.scalar(
                        text(
                            "SELECT shadow.submit_context(:selection,:context,:as_of,CAST(:allowed AS text[]))"
                        ),
                        {
                            "selection": item.selection_id,
                            "context": item.context_id,
                            "as_of": item.as_of,
                            "allowed": list(item.allowed),
                        },
                    )
            if accepted is not True:
                self._drop()
                return False
            self.accepted += 1
            return True
        except (SQLAlchemyError, TimeoutError, OSError):
            self._drop()
            return False
        except Exception as error:
            # L0 shadow submission is best effort: an unexpected driver or codec
            # error drops this intent (counted and logged by type only) instead of
            # silently ending the producer task for the rest of the process.
            self._drop()
            _LOG.warning("shadow_submit_failed error=%s", type(error).__name__)
            return False
        finally:
            self.queue.task_done()

    def report(self) -> None:
        """Log changed totals only. No identities, and never from the offer path."""
        totals = self.accepted, self.dropped
        if totals == self._reported:
            return
        self._reported = totals
        level = logging.WARNING if self.dropped else logging.INFO
        _LOG.log(level, "SHADOW_PRODUCER accepted=%d dropped=%d", *totals)

    async def _reports(self) -> None:
        while True:
            await asyncio.sleep(_REPORT_SECONDS)
            self.report()

    async def run(self) -> None:
        reporter = asyncio.create_task(self._reports())
        try:
            while True:
                await self.once()
        finally:
            reporter.cancel()
            self.report()
