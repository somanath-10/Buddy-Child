"""Deterministic aggregate evaluation. No planner, live provider, or DB imports."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from decimal import Context as DecimalContext
from math import ceil, fsum, isfinite
from random import Random
from typing import TYPE_CHECKING, Any

from child_ai.evaluation.prequential import Context, Prediction, ReplayIndex, Split, context_key
from common.experience import digest

if TYPE_CHECKING:
    from child_ai.evaluation.dataset import Dataset, Row

EVALUATION_VERSION = "p11_prequential_v2"


@dataclass(frozen=True, slots=True)
class EvaluationPolicy:
    min_bucket_trials: int = 20
    bootstrap_replicates: int = 400
    log_loss_epsilon: float = 1e-12
    calibration_bins: int = 10
    max_snapshot_age_seconds: int = 86400

    def __post_init__(self) -> None:
        if not (
            type(self.min_bucket_trials) is int
            and 1 <= self.min_bucket_trials <= 10_000_000
            and type(self.bootstrap_replicates) is int
            and 100 <= self.bootstrap_replicates <= 2000
            and type(self.log_loss_epsilon) is float
            and isfinite(self.log_loss_epsilon)
            and 1e-15 <= self.log_loss_epsilon <= 1e-3
            and type(self.calibration_bins) is int
            and 2 <= self.calibration_bins <= 25
            and type(self.max_snapshot_age_seconds) is int
            and 1 <= self.max_snapshot_age_seconds <= 31_536_000
        ):
            raise ValueError("EVALUATION_POLICY_INVALID")


@dataclass(frozen=True, slots=True)
class _Point:
    group: str
    probability: float
    label: int


def replay_predictions(
    dataset: Dataset, *, policy: EvaluationPolicy = EvaluationPolicy()
) -> tuple[Prediction, ...]:
    index = ReplayIndex(dataset)
    return (
        *(
            index.predict(
                row,
                "validation",
                min_bucket_trials=policy.min_bucket_trials,
                max_snapshot_age_seconds=policy.max_snapshot_age_seconds,
            )
            for row in dataset.validation
        ),
        *(
            index.predict(
                row,
                "holdout",
                min_bucket_trials=policy.min_bucket_trials,
                max_snapshot_age_seconds=policy.max_snapshot_age_seconds,
            )
            for row in dataset.holdout
        ),
    )


def _ratio(numer: float, denom: int) -> float | None:
    return numer / denom if denom else None


def _nearest(sorted_values: Sequence[float], quantile: float) -> float | None:
    return sorted_values[max(0, ceil(quantile * len(sorted_values)) - 1)] if sorted_values else None


def _costs(values: Sequence[int]) -> dict[str, float | int | None]:
    ordered = sorted(values)
    return {"n": len(ordered), "p50": _nearest(ordered, 0.5), "p95": _nearest(ordered, 0.95)}


def _loss(point: _Point, epsilon: float) -> tuple[float, float]:
    p = point.probability
    clipped = min(1 - epsilon, max(epsilon, p))
    # Convert the exact binary input, not its shortened decimal display. Within
    # [1e-15, 1 - 1e-15] the binary64 complement fits in 128 decimal digits.
    # Do not use the ambient Decimal context or the host's libm for this metric.
    context = DecimalContext(prec=128, rounding=ROUND_HALF_EVEN)
    prob = Decimal.from_float(clipped)
    likelihood = prob if point.label else context.subtract(1, prob)
    return ((p - point.label) ** 2, -float(context.ln(likelihood)))


def _bootstrap(
    losses: Sequence[tuple[str, float, float]],
    *,
    seed: int,
    repeats: int,
) -> tuple[list[float] | None, list[float] | None]:
    groups: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for group, brier, log_loss in losses:
        groups[group].append((brier, log_loss))
    if len(groups) < 2:
        return None, None
    summaries = [
        (len(groups[key]), fsum(x for x, _ in groups[key]), fsum(y for _, y in groups[key]))
        for key in sorted(groups)
    ]
    random = Random(seed)
    br, ll = [], []
    width = len(summaries)
    for _ in range(repeats):
        picked = random.choices(summaries, k=width)
        total = sum(n for n, _, _ in picked)
        br.append(fsum(b for _, b, _ in picked) / total)
        ll.append(fsum(loss for _, _, loss in picked) / total)
    br.sort()
    ll.sort()
    return (
        [br[ceil(0.025 * repeats) - 1], br[ceil(0.975 * repeats) - 1]],
        [ll[ceil(0.025 * repeats) - 1], ll[ceil(0.975 * repeats) - 1]],
    )


def _summary(
    points: Sequence[_Point], denominator: int, *, seed: int, policy: EvaluationPolicy
) -> dict[str, Any]:
    losses = [(pt.group, *_loss(pt, policy.log_loss_epsilon)) for pt in points]
    br, ll = _bootstrap(losses, seed=seed, repeats=policy.bootstrap_replicates)
    width = policy.calibration_bins
    bins: list[list[_Point]] = [[] for _ in range(width)]
    for point in points:
        bins[min(width - 1, int(width * point.probability))].append(point)
    return {
        "scored": len(points),
        "groups": len({point.group for point in points}),
        "coverage": _ratio(len(points), denominator),
        "brier": _ratio(fsum(b for _, b, _ in losses), len(points)),
        "log_loss": _ratio(fsum(loss for _, _, loss in losses), len(points)),
        "brier_ci95": br,
        "log_loss_ci95": ll,
        "calibration": [
            {
                "lower": i / width,
                "upper": (i + 1) / width,
                "count": len(bucket),
                "mean_prediction": _ratio(fsum(p.probability for p in bucket), len(bucket)),
                "observed_rate": _ratio(sum(p.label for p in bucket), len(bucket)),
            }
            for i, bucket in enumerate(bins)
        ],
    }


def _paired(
    points: Sequence[tuple[_Point, _Point, _Point]],
    denominator: int,
    *,
    seed: int,
    policy: EvaluationPolicy,
) -> dict[str, Any]:
    losses, vs_static, absolute = [], [], []
    for candidate, empirical, static in points:
        cb, cl = _loss(candidate, policy.log_loss_epsilon)
        eb, el = _loss(empirical, policy.log_loss_epsilon)
        sb, sl = _loss(static, policy.log_loss_epsilon)
        absolute.append((cb, eb, sb))
        losses.append((candidate.group, cb - eb, cl - el))
        vs_static.append((candidate.group, cb - sb, cl - sl))
    br, ll = _bootstrap(losses, seed=seed, repeats=policy.bootstrap_replicates)
    sbr, sll = _bootstrap(vs_static, seed=seed, repeats=policy.bootstrap_replicates)
    return {
        "scored": len(points),
        "groups": len({candidate.group for candidate, _, _ in points}),
        "coverage": _ratio(len(points), denominator),
        "candidate_brier": _ratio(fsum(cb for cb, _, _ in absolute), len(points)),
        "empirical_brier": _ratio(fsum(eb for _, eb, _ in absolute), len(points)),
        "static_brier": _ratio(fsum(sb for _, _, sb in absolute), len(points)),
        "brier_delta": _ratio(fsum(b for _, b, _ in losses), len(points)),
        "log_loss_delta": _ratio(fsum(loss for _, _, loss in losses), len(points)),
        "brier_delta_ci95": br,
        "log_loss_delta_ci95": ll,
        "vs_static_brier_delta": _ratio(fsum(b for _, b, _ in vs_static), len(points)),
        "vs_static_log_loss_delta": _ratio(fsum(loss for _, _, loss in vs_static), len(points)),
        "vs_static_brier_delta_ci95": sbr,
        "vs_static_log_loss_delta_ci95": sll,
    }


def _split(
    dataset: Dataset,
    rows: Sequence[Row],
    predictions: Sequence[Prediction],
    split: Split,
    *,
    seed: int,
    policy: EvaluationPolicy,
) -> dict[str, Any]:
    models: dict[str, list[_Point]] = {"static": [], "empirical": [], "candidate": []}
    paired: list[tuple[_Point, _Point, _Point]] = []
    slices: dict[Context, Counter[str]] = defaultdict(Counter)
    counts: Counter[str] = Counter()
    for row, prediction in zip(rows, predictions, strict=True):
        if row.observation_id != prediction.observation_id or split != prediction.split:
            raise ValueError("EVALUATION_ALIGNMENT_INVALID")
        bucket = slices[context_key(row)]
        bucket["rows"] += 1
        counts[prediction.prediction_source] += 1
        if row.strategy_id == "inspect_first":
            counts["static_heuristic_matches"] += 1
        if prediction.candidate_reason in ("late_snapshot", "stale_snapshot"):
            counts[prediction.candidate_reason] += 1
        verdict = dataset.final_label(row)
        if verdict is None:
            counts["missing"] += 1
            continue
        if verdict.label == "tombstone":
            counts["tombstone"] += 1
            continue
        if verdict.verification_rule_version != row.verification_rule_version:
            counts["incompatible"] += 1
            continue
        if verdict.label not in ("success", "failure"):
            counts["excluded"] += 1
            continue

        counts[verdict.label] += 1
        bucket["binary_labels"] += 1
        label = int(verdict.label == "success")
        fixed = _Point(row.group_id, prediction.static, label)
        models["static"].append(fixed)
        empirical = (
            _Point(row.group_id, prediction.empirical, label)
            if prediction.empirical is not None
            else None
        )
        if empirical is not None:
            models["empirical"].append(empirical)
        if prediction.candidate is not None:
            candidate = _Point(row.group_id, prediction.candidate, label)
            models["candidate"].append(candidate)
            bucket["candidate_scored"] += 1
            if empirical is not None:
                paired.append((candidate, empirical, fixed))
                bucket["paired_scored"] += 1

    binary = counts["success"] + counts["failure"]
    return {
        "rows": len(rows),
        "binary_labels": binary,
        "verified_successes": counts["success"],
        "verified_failures": counts["failure"],
        "missing_labels": counts["missing"],
        "excluded_labels": counts["excluded"],
        "incompatible_labels": counts["incompatible"],
        "tombstones": counts["tombstone"],
        "late_snapshots": counts["late_snapshot"],
        "stale_snapshots": counts["stale_snapshot"],
        "fixture_replays": counts["fixture_replay"],
        "snapshot_cutoffs": counts["snapshot_cutoff"],
        "static_heuristic_matches": counts["static_heuristic_matches"],
        "latency_ms": _costs([row.latency_ms for row in rows]),
        "cost_microunits": _costs([row.cost_microunits for row in rows]),
        "models": {
            name: _summary(values, binary, seed=seed, policy=policy)
            for name, values in models.items()
        },
        "paired": _paired(paired, binary, seed=seed, policy=policy),
        "slices": [
            {
                "task_type": key[0],
                "complexity": key[1],
                "environment": key[2],
                "agent_major_version": key[3],
                "strategy_catalog_version": key[4],
                "selector_version": key[5],
                "verification_rule_version": key[6],
                "rows": bins["rows"],
                "binary_labels": bins["binary_labels"],
                "candidate_scored": bins["candidate_scored"],
                "paired_scored": bins["paired_scored"],
            }
            for key, bins in sorted(slices.items())
        ],
    }


def evaluate(dataset: Dataset, *, policy: EvaluationPolicy = EvaluationPolicy()) -> dict[str, Any]:
    predictions = replay_predictions(dataset, policy=policy)
    split_index = len(dataset.validation)
    config = asdict(policy)
    return {
        "schema_version": 1,
        "evaluation_version": EVALUATION_VERSION,
        "dataset_sha256": dataset.manifest_sha256,
        "dataset_revision": dataset.dataset_revision,
        "seed": dataset.seed,
        "policy": config,
        "policy_sha256": digest(config),
        "split_counts": {
            "train": len(dataset.train),
            "validation": len(dataset.validation),
            "holdout": len(dataset.holdout),
        },
        "validation": _split(
            dataset,
            dataset.validation,
            predictions[:split_index],
            "validation",
            seed=dataset.seed,
            policy=policy,
        ),
        "holdout": _split(
            dataset,
            dataset.holdout,
            predictions[split_index:],
            "holdout",
            seed=dataset.seed + 1,
            policy=policy,
        ),
        "limitations": [
            "synthetic_only",
            "observed_strategy_only",
            "no_causal_claim",
            "clustered_intervals_exploratory",
            "fixture_latency_and_cost_not_live",
        ],
    }
