"""Deterministic math, abstention and safe advice contract acceptance."""

import json
from dataclasses import replace
from math import comb, fsum
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from child_ai.engine.beta import beta_estimate
from child_ai.engine.rank import RankPolicy, rank_advice
from child_ai.statistics import Statistic
from common.advice import MAX_TRIALS, validate_advice, validate_request

_CONTRACTS = Path(__file__).parents[2] / "contracts"
_STREAM = "stream_" + "1" * 32
_OTHER_STREAM = "stream_" + "2" * 32
_NOW = "2026-12-17T12:00:00Z"

pytestmark = [pytest.mark.unit]


@pytest.fixture
def request_data():
    sample = json.loads((_CONTRACTS / "advice-request.example.json").read_bytes())
    return {
        **sample,
        "context_id": "context_" + "a" * 32,
        "as_of": _NOW,
        "agent_major_version": 2,
        "verification_rule_version": 2,
    }


def row(strategy, labels, **changes):
    defaults = {
        "stream_id": _STREAM,
        "task_type": "backend_optimization",
        "complexity": "medium",
        "environment": "synthetic",
        "agent_major_version": 2,
        "selector_version": 1,
        "verification_rule_version": 2,
        "strategy_id": strategy,
        "strategy_version": 1,
        "trials": sum(label in ("success", "failure") for label in labels),
        "successes": labels.count("success"),
        "excluded": sum(label not in ("success", "failure") for label in labels),
    }
    return Statistic(**(defaults | changes))


@pytest.fixture
def trials():
    return [
        row("inspect_first", ["success"] * 18 + ["failure"] * 2),
        row("test_first", ["success"] * 11 + ["failure"] * 9),
    ]


def rank(request, rows, **overrides):
    defaults = {
        "rows": rows,
        "version": "beta_fixture_test",
        "data_as_of": _NOW,
        "watermarks": [{"stream_id": _STREAM, "seq": 40}],
    }
    return rank_advice(request, **(defaults | overrides))


def beta_integer_cdf(x, alpha, beta):
    # Independent finite binomial identity for small integral shape parameters.
    n = alpha + beta - 1
    return fsum(comb(n, k) * x**k * (1 - x) ** (n - k) for k in range(alpha, n + 1))


@pytest.mark.gate("P10-T01")
@pytest.mark.parametrize(
    ("successes", "trials_count", "mean", "low", "high"),
    [
        (18, 20, 19 / 22, 0.6962255930860759, 0.9695110323784843),
        (11, 20, 12 / 22, 0.3402063092802745, 0.7428693735935927),
        (0, 0, 0.5, 0.025, 0.975),
    ],
)
def test_p10_t01_posterior_matches_independent_beta_oracle(
    successes, trials_count, mean, low, high
):
    est = beta_estimate(successes, trials_count)
    assert est.mean == mean
    assert est.low == pytest.approx(low, abs=2e-12)
    assert est.high == pytest.approx(high, abs=2e-12)
    alpha, beta = 1 + successes, 1 + trials_count - successes
    assert beta_integer_cdf(est.low, alpha, beta) == pytest.approx(0.025, abs=2e-12)
    assert beta_integer_cdf(est.high, alpha, beta) == pytest.approx(0.975, abs=2e-12)


@pytest.mark.gate("P10-T01")
def test_p10_t01_extreme_legal_counts_and_invalid_inputs():
    left = beta_estimate(0, MAX_TRIALS)
    balanced = beta_estimate(MAX_TRIALS // 2, MAX_TRIALS)
    right = beta_estimate(MAX_TRIALS, MAX_TRIALS)
    assert 0 < left.low < left.mean < left.high < 1e-6
    assert 0.499 < balanced.low < 0.5 < balanced.high < 0.501
    assert 1 - 1e-6 < right.low < right.mean < right.high < 1
    assert right.low == pytest.approx(1 - left.high, abs=1e-14)
    for successes, total in ((True, 1), (-1, 1), (2, 1), (0, MAX_TRIALS + 1)):
        with pytest.raises(ValueError, match="BETA_COUNTS_INVALID"):
            beta_estimate(successes, total)


@pytest.mark.gate("P10-T01")
@pytest.mark.gate("P10-T04")
def test_p10_t01_toy_ranking_with_exact_scope_context_and_version(
    request_data, trials, record_property
):
    foreign = replace(trials[1], stream_id=_OTHER_STREAM, successes=20)
    other_context = replace(trials[0], complexity="high", successes=0)
    other_version = replace(trials[0], strategy_version=2, successes=0)
    other_verifier = replace(trials[0], verification_rule_version=1, successes=0)
    result = rank(request_data, [*trials, foreign, other_context, other_version, other_verifier])
    assert not result["abstain"]
    assert result["reason"] == "none"
    ranked = result["ranked"]
    assert [(score["strategy_id"], score["trials"], score["successes"]) for score in ranked] == [
        ("inspect_first", 20, 18),
        ("test_first", 20, 11),
    ]
    assert [score["posterior_mean"] for score in ranked] == [19 / 22, 12 / 22]
    for kind, obj in (("advice-request", request_data), ("advice", result)):
        schema = json.loads((_CONTRACTS / f"{kind}.schema.json").read_bytes())
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(obj)
    record_property("posterior_mean_a", ranked[0]["posterior_mean"])
    record_property("posterior_mean_b", ranked[1]["posterior_mean"])
    record_property("interval_a", (ranked[0]["interval_95_low"], ranked[0]["interval_95_high"]))
    record_property("interval_b", (ranked[1]["interval_95_low"], ranked[1]["interval_95_high"]))


@pytest.mark.gate("P10-T04")
def test_p10_t04_underpowered_stale_unknown_incompatible_or_overlapping(request_data, trials):
    checks = [
        (request_data, trials[:1], {}, "insufficient_data"),
        (request_data, [replace(trials[0], trials=19), trials[1]], {}, "insufficient_data"),
        ({**request_data, "complexity": "high"}, trials, {}, "unknown_context"),
        (request_data, trials, {"data_as_of": "2026-12-15T12:00:00Z"}, "stale"),
        ({**request_data, "strategy_catalog_version": 2}, trials, {}, "incompatible_version"),
        ({**request_data, "agent_major_version": 3}, trials, {}, "incompatible_version"),
        (
            request_data,
            [replace(row, strategy_version=2) for row in trials],
            {},
            "incompatible_version",
        ),
        (request_data, trials, {"policy": RankPolicy(max_overlap_fraction=0)}, "uncertain"),
        (request_data, [trials[0], replace(trials[1], successes=18)], {}, "uncertain"),
    ]
    for query, stats, kwargs, expected in checks:
        answer = rank(query, stats, **kwargs)
        assert answer["abstain"] and answer["ranked"] == [] and answer["reason"] == expected

    for ids in (["arbitrary_action"], ["inspect_first", "inspect_first"], []):
        with pytest.raises(ValueError, match="ADVICE_CONTRACT_INVALID"):
            validate_request({**request_data, "allowed_strategy_ids": ids})


@pytest.mark.gate("P10-T04")
def test_p10_t04_counts_summed_beyond_contract_abstain_instead_of_failing(request_data, trials):
    half = MAX_TRIALS // 2 + 1
    big = [
        replace(stat, stream_id=stream, trials=half, successes=half // (2 + index))
        for index, stat in enumerate(trials)
        for stream in (_STREAM, _OTHER_STREAM)
    ]
    marks = [{"stream_id": stream, "seq": 2 * half} for stream in (_STREAM, _OTHER_STREAM)]
    answer = rank(request_data, big, watermarks=marks)
    assert answer["abstain"] and answer["ranked"] == [] and answer["reason"] == "unavailable"


@pytest.mark.gate("P10-T08")
@pytest.mark.security
def test_p10_t08_semantic_advice_rejects_invalid_or_unrequested_content(
    request_data, trials, caplog
):
    response = rank(request_data, trials)
    [a, b] = response["ranked"]
    secret = "fixture-fake-secret-advice-content"
    invalid = [
        {"ranked": [{**a, "successes": 21}]},
        {"ranked": [{**a, "interval_95_low": 0.99, "interval_95_high": 0.01}]},
        {"ranked": [{**a, "posterior_mean": 0.75}]},
        {"ranked": [{**a, "posterior_mean": float("nan")}]},
        {"ranked": [{**a, "trials": True}]},
        {"ranked": [a, a]},
        {"ranked": [b, a]},
        {"ranked": [{**a, "strategy_id": "baseline_first"}]},
        {"ranked": [{**a, "action": secret}]},
        {"watermarks": response["watermarks"] * 2},
        {"watermarks": []},
        {"watermarks": [{"stream_id": _STREAM, "seq": 0}]},
        {"watermarks": [{"stream_id": _STREAM, "seq": 39}]},
        {"context_id": "context_" + "b" * 32},
        {"mode": "L2"},
        {"schema_version": 2.0},
        {"abstain": True},
        {"reason": "stale"},
        {"ranked": []},
        {"shell_command": secret},
    ]
    assert validate_advice(response, request_data) == response
    for mutation in invalid:
        with pytest.raises(ValueError, match="^ADVICE_CONTRACT_INVALID$") as exc:
            validate_advice({**response, **mutation}, request_data)
        assert secret not in str(exc.value)
    assert secret not in caplog.text
