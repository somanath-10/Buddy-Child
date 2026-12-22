"""Deterministic shadow-release diagnostics. No planner, runtime, or promotion ports."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from math import fsum, isfinite, sqrt
from typing import Any, Literal

from child_ai.engine.rank import COMPATIBLE_VERSIONS
from child_ai.evaluation.dataset import Dataset, Row
from child_ai.evaluation.evaluator import EvaluationPolicy, evaluate
from common.experience import digest

type DriftReason = Literal[
    "INSUFFICIENT_EVIDENCE",
    "INCOMPATIBLE_SCOPE",
    "POPULATION_SHIFT",
    "PREDICTIVE_DEGRADATION",
    "STALE_OBSERVATIONS",
]
type Bucket = tuple[str, str, str, int, int, int, int, str, int]

_TASKS = frozenset(
    {"repository_review", "backend_optimization", "regression_test", "patch_preparation"}
)
_COMPLEXITY = frozenset({"low", "medium", "high"})
_STRATEGIES = frozenset({"inspect_first", "test_first", "baseline_first"})
_CATALOG = 1
_COMPATIBLE = frozenset(
    (agent, _CATALOG, selector, rule) for agent, selector, rule in COMPATIBLE_VERSIONS
)
_MAX_ROWS = 1_000_000
_EVALUATION_POLICY = EvaluationPolicy()


def _invalid() -> ValueError:
    return ValueError("DRIFT_EVIDENCE_INVALID")


def _n(value: object) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_ROWS:
        raise _invalid()
    return value


def _bounded(value: object, lo: float, hi: float) -> float:
    if type(value) not in (int, float):
        raise _invalid()
    if not isinstance(value, (int, float)) or not lo <= value <= hi or not isfinite(value):
        raise _invalid()
    return float(value)


@dataclass(frozen=True, slots=True)
class DriftPolicy:
    """Synthetic L0 thresholds only, not a claim of statistical power."""

    min_window_rows: int = 12
    min_comparable_predictions: int = 8
    min_comparable_groups: int = 3
    tv_floor: float = 0.20
    tv_ceiling: float = 0.45
    brier_floor: float = 0.05
    brier_ceiling: float = 0.18
    stale_floor: float = 0.05
    stale_ceiling: float = 0.20
    validation_stale_margin: float = 0.025

    def __post_init__(self) -> None:
        if not all(
            _n(value) > 0
            for value in (
                self.min_window_rows,
                self.min_comparable_predictions,
                self.min_comparable_groups,
            )
        ):
            raise _invalid()
        for floor, ceiling in (
            (self.tv_floor, self.tv_ceiling),
            (self.brier_floor, self.brier_ceiling),
            (self.stale_floor, self.stale_ceiling),
        ):
            if _bounded(floor, 0, 1) > _bounded(ceiling, 0, 1):
                raise _invalid()
        _bounded(self.validation_stale_margin, 0, 1)


@dataclass(frozen=True, slots=True)
class Window:
    population: tuple[tuple[Bucket, int], ...]
    rows: int
    comparable: int
    groups: int
    paired_candidate_brier: float | None
    stale: int
    incompatible_labels: int = 0

    def __post_init__(self) -> None:
        if (
            not 0 <= _n(self.groups) <= _n(self.comparable) <= _n(self.rows)
            or not 0 <= _n(self.stale) <= self.rows
            or not 0 <= _n(self.incompatible_labels) <= self.rows
            or self.comparable > self.rows - self.stale
            or (self.paired_candidate_brier is None) != (self.comparable == 0)
            or sum(_n(count) for _, count in self.population) != self.rows
            or len(self.population) > 4096
            or len({key for key, _ in self.population}) != len(self.population)
        ):
            raise _invalid()
        if self.paired_candidate_brier is not None:
            _bounded(self.paired_candidate_brier, 0, 1)
        for (
            task,
            complexity,
            environment,
            agent,
            catalog,
            selector,
            verification,
            strategy,
            version,
        ), _ in self.population:
            if (
                task not in _TASKS
                or complexity not in _COMPLEXITY
                or environment not in ("synthetic", "authorized_pilot")
                or strategy not in _STRATEGIES
                or not all(
                    1 <= _n(value) <= 100
                    for value in (agent, catalog, selector, verification, version)
                )
            ):
                raise _invalid()


@dataclass(frozen=True, slots=True)
class DriftDecision:
    policy_sha256: str
    validation_n: int
    candidate_n: int
    comparable_predictions: int
    total_variation: float | None
    brier_degradation: float | None
    stale_fraction: float | None
    incompatible_n: int
    reasons: tuple[DriftReason, ...]
    tv_limit: float
    brier_limit: float
    stale_limit: float

    @property
    def status(self) -> Literal["CLEAR", "ABSTAIN"]:
        return "ABSTAIN" if self.reasons else "CLEAR"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "status": self.status,
            **asdict(self),
            "reasons": list(self.reasons),
        }


def assess_windows(
    validation: Window, candidate: Window, *, policy: DriftPolicy = DriftPolicy()
) -> DriftDecision:
    """Fit tolerances solely from frozen validation. Holdout can only pass or fail them."""
    tv_limit = min(policy.tv_ceiling, max(policy.tv_floor, 0.85 / sqrt(max(1, validation.rows))))
    brier_limit = min(
        policy.brier_ceiling,
        max(policy.brier_floor, 0.55 / sqrt(max(1, validation.comparable))),
    )
    validation_stale = validation.stale / max(1, validation.rows)
    stale_limit = min(
        policy.stale_ceiling,
        max(policy.stale_floor, validation_stale + policy.validation_stale_margin),
    )
    policy_sha256 = digest(
        {
            "policy": asdict(policy),
            "validation": {**asdict(validation), "population": sorted(validation.population)},
            "limits": [tv_limit, brier_limit, stale_limit],
        }
    )
    ref = dict(validation.population)
    next_population = dict(candidate.population)
    variation = None
    if validation.rows and candidate.rows:
        variation = (
            fsum(
                abs(
                    ref.get(key, 0) / validation.rows - next_population.get(key, 0) / candidate.rows
                )
                for key in sorted(ref.keys() | next_population.keys())
            )
            / 2
        )
    degradation = None
    if (
        validation.paired_candidate_brier is not None
        and candidate.paired_candidate_brier is not None
    ):
        degradation = candidate.paired_candidate_brier - validation.paired_candidate_brier
    stale = candidate.stale / candidate.rows if candidate.rows else None
    incompatible = sum(
        window.incompatible_labels
        + sum(count for key, count in window.population if not _compatible_key(key))
        for window in (validation, candidate)
    )
    reasons: list[DriftReason] = []
    if any(
        window.rows < policy.min_window_rows
        or window.comparable < policy.min_comparable_predictions
        or window.groups < policy.min_comparable_groups
        for window in (validation, candidate)
    ):
        reasons.append("INSUFFICIENT_EVIDENCE")
    if incompatible:
        reasons.append("INCOMPATIBLE_SCOPE")
    if variation is not None and variation > tv_limit:
        reasons.append("POPULATION_SHIFT")
    if degradation is not None and degradation > brier_limit:
        reasons.append("PREDICTIVE_DEGRADATION")
    if validation_stale > stale_limit or (stale is not None and stale > stale_limit):
        reasons.append("STALE_OBSERVATIONS")
    return DriftDecision(
        policy_sha256,
        validation.rows,
        candidate.rows,
        min(validation.comparable, candidate.comparable),
        variation,
        degradation,
        stale,
        incompatible,
        tuple(reasons),
        tv_limit,
        brier_limit,
        stale_limit,
    )


def _key(row: Row) -> Bucket:
    return (
        row.task_type,
        row.complexity,
        row.environment,
        row.agent_major_version,
        row.strategy_catalog_version,
        row.selector_version,
        row.verification_rule_version,
        row.strategy_id,
        row.strategy_version,
    )


def _compatible_key(key: Bucket) -> bool:
    _, _, environment, agent, catalog, selector, rule, _, version = key
    return (
        environment == "synthetic"
        and version == 1
        and (agent, catalog, selector, rule) in _COMPATIBLE
    )


def _window(dataset: Dataset, rows: tuple[Row, ...], metrics: Mapping[str, Any]) -> Window:
    if metrics["rows"] != len(rows):
        raise _invalid()
    population: Counter[Bucket] = Counter(_key(row) for row in rows)
    incompatible_labels = sum(
        1
        for row in rows
        if _compatible_key(_key(row))
        and (verdict := dataset.final_label(row)) is not None
        and verdict.verification_rule_version != row.verification_rule_version
    )
    return Window(
        tuple(sorted(population.items())),
        len(rows),
        metrics["paired"]["scored"],
        metrics["paired"]["groups"],
        metrics["paired"]["candidate_brier"],
        metrics["late_snapshots"] + metrics["stale_snapshots"],
        incompatible_labels,
    )


def assess_dataset(
    dataset: Dataset,
    report: Mapping[str, Any] | None = None,
    *,
    policy: DriftPolicy = DriftPolicy(),
    evaluation_policy: EvaluationPolicy = _EVALUATION_POLICY,
) -> DriftDecision:
    """Bind drift evidence to the exact trusted replay; caller reports aren't authority."""
    trusted = evaluate(dataset, policy=evaluation_policy)
    if report is not None:
        try:
            matches = digest(report) == digest(trusted)
        except (ValueError, TypeError, RecursionError) as error:
            raise _invalid() from error
        if not matches:
            raise _invalid()
    return assess_windows(
        _window(dataset, dataset.validation, trusted["validation"]),
        _window(dataset, dataset.holdout, trusted["holdout"]),
        policy=policy,
    )
