"""Exact-context comparisons from a scoped immutable learner snapshot."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from child_ai.engine.beta import Estimate, beta_estimate
from common.advice import MAX_TRIALS, AbstainReason, StrategyId, parse_request, validate_advice

if TYPE_CHECKING:
    from child_ai.statistics import Statistic

# Strategy version 1 in the reviewed catalog; never borrow counts across these keys.
_CATALOG_VERSION = 1
_STRATEGY_VERSION = 1
# The one reviewed table of compatible (agent major, selector, verification rule)
# versions; the release registry and drift checks use this same table.
COMPATIBLE_VERSIONS = frozenset({(1, 1, 1), (2, 1, 2)})


@dataclass(frozen=True, slots=True)
class RankPolicy:
    min_trials: int = 20
    max_overlap_fraction: float = 0.25
    max_staleness_seconds: int = 86400

    def __post_init__(self) -> None:
        if not (
            type(self.min_trials) is int
            and 1 <= self.min_trials <= MAX_TRIALS
            and type(self.max_overlap_fraction) in (float, int)
            and isfinite(self.max_overlap_fraction)
            and 0 <= self.max_overlap_fraction <= 1
            and type(self.max_staleness_seconds) is int
            and 1 <= self.max_staleness_seconds <= 31_536_000
        ):
            raise ValueError("ADVICE_POLICY_INVALID")


def _overlap(a: Estimate, b: Estimate) -> float:
    overlap = min(a.high, b.high) - max(a.low, b.low)
    width = min(a.high - a.low, b.high - b.low)
    if overlap <= 0:
        return 0
    return overlap / width if width > 0 else 1


def rank_advice(
    request: object,
    *,
    rows: Sequence[Statistic],
    version: str,
    data_as_of: str,
    watermarks: Sequence[Mapping[str, object]],
    strategy_catalog_version: int = _CATALOG_VERSION,
    policy: RankPolicy = RankPolicy(),
) -> dict[str, Any]:
    query = parse_request(request)
    base = {
        "schema_version": 2,
        "context_id": query.context_id,
        "advice_id": f"advice_{uuid4().hex}",
        "learner_version": version,
        "data_as_of": data_as_of,
        "watermarks": [dict(mark) for mark in watermarks],
        "mode": "L0",
    }

    def abstain(reason: AbstainReason) -> dict[str, Any]:
        return validate_advice({**base, "reason": reason, "abstain": True, "ranked": []}, query)

    if (
        query.strategy_catalog_version != _CATALOG_VERSION
        or strategy_catalog_version != _CATALOG_VERSION
        or (query.agent_major_version, query.selector_version, query.verification_rule_version)
        not in COMPATIBLE_VERSIONS
    ):
        return abstain("incompatible_version")
    if query.environment != "synthetic":
        return abstain("unknown_context")
    age = (datetime.fromisoformat(query.as_of) - datetime.fromisoformat(data_as_of)).total_seconds()
    if age > policy.max_staleness_seconds:
        return abstain("stale")

    streams = {mark["stream_id"] for mark in watermarks}
    allowed = set(query.allowed_strategy_ids)
    seen: set[tuple[str, str]] = set()
    counts: dict[StrategyId, tuple[int, int]] = {}
    unmatched_version = False
    for row in rows:
        if row.stream_id not in streams or (
            row.task_type,
            row.complexity,
            row.environment,
            row.agent_major_version,
            row.selector_version,
            row.verification_rule_version,
        ) != (
            query.task_type,
            query.complexity,
            query.environment,
            query.agent_major_version,
            query.selector_version,
            query.verification_rule_version,
        ):
            continue
        for strategy in query.allowed_strategy_ids:
            if row.strategy_id != strategy:
                continue
            if row.strategy_version != _STRATEGY_VERSION:
                unmatched_version = True
                break
            key = row.stream_id, strategy
            if (
                key in seen
                or type(row.trials) is not int
                or type(row.successes) is not int
                or not 0 <= row.successes <= row.trials
            ):
                raise ValueError("ADVICE_STATS_INVALID")
            seen.add(key)
            successes, trials = counts.get(strategy, (0, 0))
            counts[strategy] = successes + row.successes, trials + row.trials
            break
    if not counts:
        return abstain("incompatible_version" if unmatched_version else "unknown_context")
    if any(trials > MAX_TRIALS for _, trials in counts.values()):
        # Per-stream counts are in range, but their sum cannot be stated in the
        # advice contract: abstain rather than fail the whole request.
        return abstain("unavailable")
    if counts.keys() != allowed or any(trials < policy.min_trials for _, trials in counts.values()):
        return abstain("insufficient_data")
    ranked = sorted(
        (
            (strategy, successes, trials, beta_estimate(successes, trials))
            for strategy, (successes, trials) in counts.items()
        ),
        key=lambda item: (-item[3].mean, item[0]),
    )
    if any(
        _overlap(a[3], b[3]) > policy.max_overlap_fraction
        for a, b in zip(ranked, ranked[1:], strict=False)
    ):
        return abstain("uncertain")
    response = [
        {
            "strategy_id": strategy,
            "successes": successes,
            "trials": trials,
            "posterior_mean": estimate.mean,
            "interval_95_low": estimate.low,
            "interval_95_high": estimate.high,
        }
        for strategy, successes, trials, estimate in ranked
    ]
    return validate_advice({**base, "ranked": response, "abstain": False, "reason": "none"}, query)
