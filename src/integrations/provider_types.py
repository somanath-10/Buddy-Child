"""Neutral reply types shared by provider simulators and read-only verification."""

from dataclasses import dataclass
from enum import StrEnum


class FakeMode(StrEnum):
    SUCCESS = "success"
    DEFINITE_FAILURE = "definite_failure"
    COMMIT_THEN_TIMEOUT = "commit_then_timeout"
    TIMEOUT_BEFORE_EFFECT = "timeout_before_effect"
    UNKNOWN = "unknown"


class ProviderState(StrEnum):
    SUCCEEDED = "succeeded"
    DEFINITE_FAILURE = "definite_failure"
    UNKNOWN = "unknown"
    ABSENT = "absent"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True, slots=True)
class ProviderResult:
    state: ProviderState
    receipt_digest: str | None = None
