"""Failure classification that must not turn an outage into a verdict, or a verdict into review.

No Temporal service is needed: evidence checks run directly, and the supervisor cases
replace the temporalio.workflow API with a deterministic in-process stub. Replay of
recorded histories is covered by test_workflow_contracts.py.
"""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from temporalio.exceptions import ApplicationError

from buddy.artifact_service import ArtifactDenied, ArtifactUnavailable
from buddy.workflows import goal_workflow as gw
from buddy.workflows.evidence import ReadChecks, TaskArtifacts
from integrations.object_store import BlobError

pytestmark = pytest.mark.unit


def hidden(trigger: Exception) -> ArtifactUnavailable:
    """The artifact service's opaque error, raised from a store fault as it does."""
    try:
        try:
            raise trigger
        except Exception:
            raise ArtifactUnavailable() from None
    except ArtifactUnavailable as error:
        return error


class Store:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def read_verified(self, *_args, **_kwargs):
        raise self.error

    async def stage(self, *_args, **_kwargs):
        raise self.error


def classify(error: Exception, monkeypatch) -> list[ApplicationError]:
    import buddy.workflows.evidence as evidence

    monkeypatch.setattr(evidence, "fixture_preimage", lambda *_args: b"{}")
    check = ReadChecks(scope=None, inputs=((None, "0" * 64),))  # type: ignore[arg-type]
    staging = TaskArtifacts(Store(error), check, None, None, None, "", {})  # type: ignore[arg-type]
    raised = []
    for call in (check.verify(Store(error)), staging.stage({}, None)):  # type: ignore[arg-type]
        with pytest.raises(ApplicationError) as failure:
            asyncio.run(call)
        raised.append(failure.value)
    return raised


@pytest.mark.gate("P04-T03")
@pytest.mark.parametrize(
    "error",
    [
        ConnectionResetError("object store reset"),
        TimeoutError(),
        BlobError("unreachable"),
        hidden(BlobError("put failed")),
        hidden(OSError("dns")),
        OperationalError("SELECT 1", {}, Exception("connection refused")),
    ],
    ids=["reset", "timeout", "blob", "hidden-blob", "hidden-os", "database"],
)
def test_evidence_outage_is_retryable_never_a_denial(error, monkeypatch):
    for failure in classify(error, monkeypatch):
        assert failure.type == "TRANSIENT" and not failure.non_retryable
        assert failure.message == "ARTIFACT_STORAGE_UNAVAILABLE"
        # No provider, path or connection detail reaches workflow history.
        assert failure.__cause__ is None and failure.details == ()


@pytest.mark.gate("P04-T03")
@pytest.mark.parametrize(
    "error",
    [
        ArtifactDenied(),
        hidden(ArtifactDenied()),  # digest or size mismatch on read-back
        ArtifactUnavailable(),  # no configured store
        IntegrityError("INSERT", {}, Exception("duplicate")),
        RuntimeError("unexpected"),
    ],
    ids=["denied", "integrity-check", "unconfigured", "constraint", "unknown"],
)
def test_evidence_verdicts_stay_definite(error, monkeypatch):
    verify, stage = classify(error, monkeypatch)
    assert (verify.message, stage.message) == ("ARTIFACT_UNVERIFIED", "ARTIFACT_UNAVAILABLE")
    assert {verify.type, stage.type} == {"DENIED"} and verify.non_retryable


def backoff(policy, attempts: int) -> float:
    """Temporal's waits between the first `attempts` deliveries."""
    initial = policy.initial_interval.total_seconds()
    ceiling = policy.maximum_interval.total_seconds()
    return sum(
        min(initial * policy.backoff_coefficient**step, ceiling) for step in range(attempts - 1)
    )


@pytest.mark.gate("P04-T03")
def test_task_outage_ends_by_timeout_before_attempts_run_out():
    """An exhausted run_task outage must end as a timeout, which the supervisor reviews.

    If the attempt count ran out first, the last TRANSIENT cause would read as a
    known failed task even though Tasks holds no definite failure for it.
    """
    policy = gw.TASK_RETRY
    assert "TRANSIENT" not in policy.non_retryable_error_types
    assert timedelta(seconds=backoff(policy, policy.maximum_attempts)) > gw.TASK_OUTAGE_LIMIT
