"""P10 L0 wire validation, shared by the advice service and the shadow observer."""

from datetime import datetime
from math import isfinite
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from common.experience import MAX_SEQ

MAX_TRIALS = 10_000_000
MEAN_TOLERANCE = 1e-6

type StrategyId = Literal["inspect_first", "test_first", "baseline_first"]
type TaskType = Literal[
    "repository_review", "backend_optimization", "regression_test", "patch_preparation"
]
type Complexity = Literal["low", "medium", "high"]
type Environment = Literal["synthetic", "authorized_pilot"]
type AbstainReason = Literal[
    "insufficient_data",
    "unknown_context",
    "uncertain",
    "stale",
    "incompatible_version",
    "unavailable",
]
type _Version = Annotated[int, Field(ge=1, le=100)]
type _ContextId = Annotated[str, Field(pattern=r"^context_[0-9a-f]{32}$")]
type _AdviceId = Annotated[str, Field(pattern=r"^advice_[0-9a-f]{32}$")]
type _StreamId = Annotated[str, Field(pattern=r"^stream_[0-9a-f]{32}$")]
type _LearnerVersion = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")]
type _Count = Annotated[int, Field(ge=0, le=MAX_TRIALS)]
type _Probability = (
    Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | Annotated[int, Field(ge=0, le=1)]
)
type _UTC = Annotated[
    str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$")
]

ADVICE_CONTRACT_INVALID = "ADVICE_CONTRACT_INVALID"


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class _Context(_Wire):
    schema_version: Annotated[int, Field(ge=2, le=2)]
    context_id: _ContextId


class AdviceRequest(_Context):
    as_of: _UTC
    task_type: TaskType
    complexity: Complexity
    environment: Environment
    agent_major_version: _Version
    strategy_catalog_version: _Version
    selector_version: _Version
    allowed_strategy_ids: Annotated[list[StrategyId], Field(min_length=1, max_length=3)]
    verification_rule_version: _Version

    @field_validator("as_of")
    @classmethod
    def calendar_time(cls, value: str) -> str:
        datetime.fromisoformat(value)
        return value

    @field_validator("allowed_strategy_ids")
    @classmethod
    def unique_strategies(cls, value: list[StrategyId]) -> list[StrategyId]:
        if len(value) != len(set(value)):
            raise ValueError("duplicate strategy")
        return value


class _Watermark(_Wire):
    stream_id: _StreamId
    seq: Annotated[int, Field(ge=0, le=MAX_SEQ)]


class _RankedStrategy(_Wire):
    strategy_id: StrategyId
    trials: _Count
    successes: _Count
    posterior_mean: _Probability
    interval_95_low: _Probability
    interval_95_high: _Probability

    @model_validator(mode="after")
    def check_estimate(self) -> Self:
        if not 0 <= self.successes <= self.trials:
            raise ValueError("inconsistent counts")
        estimates = (self.interval_95_low, self.posterior_mean, self.interval_95_high)
        if not (
            all(isfinite(x) for x in estimates)
            and 0 <= estimates[0] <= estimates[1] <= estimates[2] <= 1
        ):
            raise ValueError("inconsistent interval")
        if abs(self.posterior_mean - (self.successes + 1) / (self.trials + 2)) > MEAN_TOLERANCE:
            raise ValueError("inconsistent mean")
        return self


class _Advice(_Context):
    advice_id: _AdviceId
    learner_version: _LearnerVersion
    data_as_of: _UTC
    watermarks: Annotated[list[_Watermark], Field(max_length=100)]
    mode: Literal["L0"]
    abstain: bool
    reason: Literal["none"] | AbstainReason
    ranked: Annotated[list[_RankedStrategy], Field(max_length=3)]

    @field_validator("data_as_of")
    @classmethod
    def calendar_time(cls, value: str) -> str:
        datetime.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def check_rankings(self) -> Self:
        if self.abstain == bool(self.ranked) or self.abstain == (self.reason == "none"):
            raise ValueError("inconsistent abstention")
        if len({watermark.stream_id for watermark in self.watermarks}) != len(self.watermarks):
            raise ValueError("duplicate watermark")
        if not self.abstain and (
            any(row.trials == 0 for row in self.ranked)
            or sum(row.trials for row in self.ranked) > sum(mark.seq for mark in self.watermarks)
        ):
            raise ValueError("advice lacks a sufficient data watermark")
        if len({row.strategy_id for row in self.ranked}) != len(self.ranked):
            raise ValueError("duplicate rank")
        scores = [row.posterior_mean for row in self.ranked]
        if scores != sorted(scores, reverse=True):
            raise ValueError("ranks not ordered")
        return self


def parse_request(obj: object) -> AdviceRequest:
    try:
        return AdviceRequest.model_validate(obj)
    except ValidationError:
        raise ValueError(ADVICE_CONTRACT_INVALID) from None


def validate_request(obj: object) -> dict[str, Any]:
    return parse_request(obj).model_dump()


def validate_advice(obj: object, request: object) -> dict[str, Any]:
    """Validate safe diagnostics; timing eligibility is checked against trusted publication."""
    expected = request if isinstance(request, AdviceRequest) else parse_request(request)
    try:
        advice = _Advice.model_validate(obj)
    except ValidationError:
        raise ValueError(ADVICE_CONTRACT_INVALID) from None
    if advice.context_id != expected.context_id or (
        not {row.strategy_id for row in advice.ranked}.issubset(expected.allowed_strategy_ids)
    ):
        raise ValueError(ADVICE_CONTRACT_INVALID)
    return advice.model_dump()
