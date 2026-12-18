"""Equal-tail Beta-binomial estimate with bounded, deterministic numerical work."""

from dataclasses import dataclass
from math import copysign, exp, expm1, isfinite, lgamma, log, log1p

from common.advice import MAX_TRIALS

_TINY = 1e-300
_CONVERGENCE = 2e-14
_MAX_ITERATIONS = 2048


@dataclass(frozen=True, slots=True)
class Estimate:
    mean: float
    low: float
    high: float


def _nonzero(x: float) -> float:
    return x if abs(x) >= _TINY else copysign(_TINY, x)


def _fraction(x: float, a: int, b: int) -> float:
    """Modified Lentz evaluation of the incomplete beta continued fraction."""
    c = 1.0
    d = 1.0 / _nonzero(1.0 - (a + b) * x / (a + 1))
    value = d
    for m in range(1, _MAX_ITERATIONS + 1):
        even = 2 * m
        term = m * (b - m) * x / ((a + even - 1) * (a + even))
        d = 1.0 / _nonzero(1.0 + term * d)
        c = _nonzero(1.0 + term / c)
        value *= d * c
        term = -(a + m) * (a + b + m) * x / ((a + even) * (a + even + 1))
        d = 1.0 / _nonzero(1.0 + term * d)
        c = _nonzero(1.0 + term / c)
        increment = d * c
        value *= increment
        if abs(increment - 1.0) < _CONVERGENCE:
            return value
    raise ValueError("BETA_CONVERGENCE_FAILED")


def _cdf(x: float, a: int, b: int, log_norm: float) -> float:
    norm = exp(log_norm + a * log(x) + b * log1p(-x))
    if norm == 0:
        return float(x > a / (a + b))
    if x < (a + 1) / (a + b + 2):
        return norm * _fraction(x, a, b) / a
    return 1.0 - norm * _fraction(1.0 - x, b, a) / b


def _lower(a: int, b: int) -> float:
    if a == 1:
        return -expm1(log1p(-0.025) / b)
    if b == 1:
        return exp(log(0.025) / a)
    log_norm = lgamma(a + b) - lgamma(a) - lgamma(b)
    low, high = 0.0, 1.0
    for _ in range(52):
        x = (low + high) / 2.0
        if _cdf(x, a, b, log_norm) < 0.025:
            low = x
        else:
            high = x
    return (low + high) / 2.0


def beta_estimate(successes: int, trials: int) -> Estimate:
    if (
        type(successes) is not int
        or type(trials) is not int
        or not 0 <= successes <= trials <= MAX_TRIALS
    ):
        raise ValueError("BETA_COUNTS_INVALID")
    alpha, beta = 1 + successes, 1 + trials - successes
    mean = alpha / (alpha + beta)
    low, high = _lower(alpha, beta), 1.0 - _lower(beta, alpha)
    if not (all(isfinite(x) for x in (mean, low, high)) and 0 <= low <= mean <= high <= 1):
        raise ValueError("BETA_ESTIMATE_INVALID")
    return Estimate(mean, low, high)
