"""Offline replay indexed by verified commit sequence, never by event claim time."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from common.advice import MAX_TRIALS

if TYPE_CHECKING:
    from child_ai.evaluation.dataset import Dataset, Row, Verdict

type Split = Literal["validation", "holdout"]
type Context = tuple[str, str, str, int, int, int, int]


@dataclass(frozen=True, slots=True)
class Prediction:
    observation_id: str
    split: Split
    cutoff_seq: int
    static: float
    empirical: float | None
    candidate: float | None
    candidate_reason: Literal["none", "insufficient_data", "late_snapshot", "stale_snapshot"]
    prediction_source: Literal["fixture_replay", "snapshot_cutoff"]
    trials: int
    successes: int


def context_key(row: Row, *, rule: int | None = None) -> Context:
    return (
        row.task_type,
        row.complexity,
        row.environment,
        row.agent_major_version,
        row.strategy_catalog_version,
        row.selector_version,
        row.verification_rule_version if rule is None else rule,
    )


type Bucket = tuple[Context, str, int]


def _key(row: Row, *, rule: int | None = None) -> Bucket:
    return context_key(row, rule=rule), row.strategy_id, row.strategy_version


class ReplayIndex:
    def __init__(self, dataset: Dataset) -> None:
        ordered = sorted(
            (
                (verdict.seq, row, verdict)
                for row in (*dataset.train, *dataset.validation, *dataset.holdout)
                for verdict in dataset.verdicts(row)
            ),
            key=lambda item: item[0],
        )
        self.times: list[datetime] = []
        self._series: dict[Bucket, list[tuple[int, int, int]]] = defaultdict(list)
        effective: dict[str, Verdict] = {}
        for seq, row, verdict in ordered:
            if seq != 1 + len(self.times) or (self.times and verdict.committed_at < self.times[-1]):
                raise ValueError("EVALUATION_TIMELINE_INVALID")
            self.times.append(verdict.committed_at)
            old = effective.get(row.observation_id)
            if old is not None:
                self._change(row, old, seq, -1)
            self._change(row, verdict, seq, 1)
            effective[row.observation_id] = verdict

    def _change(self, row: Row, verdict: Verdict, seq: int, step: int) -> None:
        if verdict.label not in ("success", "failure"):
            return
        series = self._series[_key(row, rule=verdict.verification_rule_version)]
        _, trials, successes = series[-1] if series else (0, 0, 0)
        trials += step
        successes += step * (verdict.label == "success")
        if not 0 <= successes <= trials <= MAX_TRIALS:
            raise ValueError("EVALUATION_COUNTS_INVALID")
        series.append((seq, trials, successes))

    def predict(
        self,
        row: Row,
        split: Split,
        *,
        min_bucket_trials: int,
        max_snapshot_age_seconds: int,
    ) -> Prediction:
        # Equal timestamps alone cannot prove the verdict was available before selection.
        seen = bisect_left(self.times, row.decision_at)
        cutoff = min(seen, row.decision_watermark)
        recorded = row.snapshot_available_at is not None
        late = False
        snapshot_at: datetime | None = None
        if recorded:
            assert row.snapshot_available_at is not None
            assert row.snapshot_data_as_of is not None and row.snapshot_watermark is not None
            late = (
                row.snapshot_available_at > row.decision_at
                or row.snapshot_data_as_of > row.decision_at
                or row.snapshot_watermark > cutoff
            )
            if not late:
                cutoff = min(cutoff, row.snapshot_watermark)
                snapshot_at = row.snapshot_data_as_of
        elif cutoff:
            snapshot_at = self.times[cutoff - 1]

        series = self._series.get(_key(row), [])
        offset = bisect_right(series, cutoff, key=lambda item: item[0])
        _, trials, successes = series[offset - 1] if offset else (0, 0, 0)
        empirical = successes / trials if trials else None
        candidate = None
        reason: Literal["none", "insufficient_data", "late_snapshot", "stale_snapshot"]
        if late:
            reason = "late_snapshot"
        elif (
            snapshot_at is not None
            and (row.decision_at - snapshot_at).total_seconds() > max_snapshot_age_seconds
        ):
            reason = "stale_snapshot"
        elif trials < min_bucket_trials:
            reason = "insufficient_data"
        else:
            reason = "none"
            # Beta(1,1) is frozen in P10; only its predictive mean is scored here.
            candidate = (successes + 1) / (trials + 2)
        return Prediction(
            row.observation_id,
            split,
            cutoff,
            0.5,
            empirical,
            candidate,
            reason,
            "snapshot_cutoff" if recorded else "fixture_replay",
            trials,
            successes,
        )
