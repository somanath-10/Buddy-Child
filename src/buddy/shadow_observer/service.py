"""A diagnostic-only poller; never returns advice to any workflow."""

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from time import monotonic
from typing import Any, Protocol

from buddy.shadow_observer.client import AdviceReply, AdviceUnavailable, InvalidAdvice
from buddy.shadow_observer.store import ObservationStore
from common.advice import validate_advice, validate_request


class Ranker(Protocol):
    async def rank(self, request: dict[str, Any]) -> AdviceReply: ...


class ShadowObserver:
    def __init__(
        self,
        store: ObservationStore,
        client: Ranker,
        *,
        timeout: float = 0.3,
        failure_threshold: int = 2,
        cooldown: float = 20,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if not (0 < timeout <= 0.3 and 1 <= failure_threshold <= 5 and 0 < cooldown <= 30):
            raise ValueError("invalid shadow limits")
        self.store, self.client, self.timeout = store, client, timeout
        self._threshold, self._cooldown, self._clock = failure_threshold, cooldown, clock
        self._failures = 0
        self._open_until = 0.0

    async def poll_one(self) -> str | None:
        job = await self.store.claim()
        if job is None:
            return None
        started = self._clock()
        observation: dict[str, Any] | None = None
        available: datetime | None = None
        if started < self._open_until:
            # Do not extend the deadline for an observation we didn't attempt.
            status = "CIRCUIT_OPEN"
        else:
            try:
                request = validate_request(job.request)
                if request["context_id"] != job.context_id:
                    raise ValueError("invalid shadow context")
                async with asyncio.timeout(self.timeout):
                    reply = await self.client.rank(request)
                if (
                    not isinstance(reply, AdviceReply)
                    or not isinstance(reply.snapshot_available_at, datetime)
                    or reply.snapshot_available_at.utcoffset() != timedelta(0)
                ):
                    raise ValueError("invalid shadow snapshot")
                observation = validate_advice(reply.advice, request)
                available = reply.snapshot_available_at
                status = "ABSTAIN" if observation["abstain"] else "ADVICE"
            except TimeoutError:
                status = "TIMEOUT"
            except (InvalidAdvice, ValueError, TypeError, RecursionError):
                status = "INVALID"
            except AdviceUnavailable:
                status = "UNAVAILABLE"
            if status in {"ADVICE", "ABSTAIN"}:
                self._failures = 0
                self._open_until = 0.0
            else:
                # A failed half-open probe starts a new bounded cooldown.
                self._failures = min(self._threshold, self._failures + 1)
                if self._failures == self._threshold:
                    self._open_until = self._clock() + self._cooldown
        latency = min(30000, max(0, round((self._clock() - started) * 1000)))
        # Bad replies never cross the port, even for errors after partial decoding.
        finished = await self.store.complete(
            job,
            status,
            observation if status in {"ADVICE", "ABSTAIN"} else None,
            latency,
            available if status in {"ADVICE", "ABSTAIN"} else None,
        )
        return status if finished else "SUPERSEDED"
