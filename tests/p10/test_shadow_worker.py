"""Bounded L0 observer faults, without granting any planning authority."""

import asyncio
from collections import deque
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from buddy.shadow_observer.client import AdviceReply, AdviceUnavailable
from buddy.shadow_observer.service import ShadowObserver
from buddy.shadow_observer.store import ObservationJob
from common.advice_auth import utc_time
from common.experience import canonical


def context(context_id, as_of):
    return {
        "schema_version": 2,
        "context_id": context_id,
        "as_of": utc_time(as_of),
        "task_type": "patch_preparation",
        "complexity": "low",
        "environment": "synthetic",
        "agent_major_version": 1,
        "strategy_catalog_version": 1,
        "selector_version": 1,
        "allowed_strategy_ids": ["baseline_first"],
        "verification_rule_version": 1,
    }


def advice_for(request, *, data_time, strategy=None):
    key = strategy or request["allowed_strategy_ids"][0]
    return {
        "schema_version": 2,
        "context_id": request["context_id"],
        "advice_id": f"advice_{uuid4().hex}",
        "learner_version": "beta_v1",
        "data_as_of": utc_time(data_time),
        "watermarks": [{"stream_id": f"stream_{uuid4().hex}", "seq": 20}],
        "mode": "L0",
        "abstain": False,
        "reason": "none",
        "ranked": [
            {
                "strategy_id": key,
                "trials": 20,
                "successes": 18,
                "posterior_mean": 19 / 22,
                "interval_95_low": 0.6962255,
                "interval_95_high": 0.9695110,
            }
        ],
    }


class Jobs:
    def __init__(self, count):
        now = datetime.now(UTC)
        self.jobs = deque(
            ObservationJob(key, uuid4(), context(key, now))
            for key in (f"context_{uuid4().hex}" for _ in range(count))
        )
        self.results = []

    async def claim(self):
        return self.jobs.popleft() if self.jobs else None

    async def complete(self, job, status, payload, latency, available):
        self.results.append((job.context_id, status, payload, latency, available))
        return True


class ScriptedRanker:
    def __init__(self, actions):
        self.actions = deque(actions)
        self.calls = 0

    async def rank(self, request):
        self.calls += 1
        action = self.actions.popleft()
        if action == "slow":
            await asyncio.Event().wait()
        if action == "offline":
            raise AdviceUnavailable("synthetic connection lost")
        time = datetime.fromisoformat(request["as_of"]) - timedelta(seconds=1)
        advice = advice_for(request, data_time=time)
        if action == "hostile":
            advice["protected_action"] = "synthetic-forbidden-effect"
        return AdviceReply(advice=advice, snapshot_available_at=time)


@pytest.mark.gate("P10-T05")
@pytest.mark.gate("P10-T08")
@pytest.mark.chaos
def test_worker_enforces_deadline_breaker_and_invalid_advice_never_stored(record_property):
    async def run():
        fake_clock = 100.0
        store = Jobs(6)
        ranker = ScriptedRanker(["slow", "offline", "hostile", "fast"])
        observer = ShadowObserver(
            store, ranker, timeout=0.03, failure_threshold=2, cooldown=10, clock=lambda: fake_clock
        )
        async with asyncio.timeout(1):
            assert await observer.poll_one() == "TIMEOUT"
            assert await observer.poll_one() == "UNAVAILABLE"
            assert await observer.poll_one() == "CIRCUIT_OPEN"
            assert ranker.calls == 2
            fake_clock = 111
            assert await observer.poll_one() == "INVALID"
            assert await observer.poll_one() == "CIRCUIT_OPEN"
            assert ranker.calls == 3
            fake_clock = 122
            assert await observer.poll_one() == "ADVICE"
            assert await observer.poll_one() is None
        assert ranker.calls == 4
        assert all(
            payload is None and available is None
            for _, _, payload, _, available in store.results[:-1]
        )
        assert b"synthetic-forbidden-effect" not in canonical(
            [result[2] for result in store.results]
        )
        record_property("timed_out_client_calls", 1)
        record_property("suppressed_while_open", 2)
        record_property("validated_reply_after_recovery", True)

    asyncio.run(run())
