"""Failure classification that must not turn an outage into a verdict, or a verdict into review.

No Temporal service is needed: evidence checks run directly, and the supervisor cases
replace the temporalio.workflow API with a deterministic in-process stub. Replay of
recorded histories is covered by test_workflow_contracts.py.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.client import RemoteDisconnected
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from temporalio import workflow
from temporalio.api.common.v1 import Payload
from temporalio.exceptions import ActivityError, ApplicationError, RetryState, TimeoutType
from temporalio.exceptions import TimeoutError as ActivityTimeout

from buddy.artifact_service import ArtifactDenied, ArtifactUnavailable
from buddy.workflows import goal_workflow as gw
from buddy.workflows.contracts import PlanSnapshot, TaskRef, start_command_id
from buddy.workflows.evidence import ReadChecks, TaskArtifacts
from integrations.object_store import BlobError

pytestmark = pytest.mark.unit


def wrapped(*chain: Exception) -> Exception:
    """Raise each error while handling the previous one, as the store and service do."""
    error: Exception | None = None
    for outer in chain:
        try:
            if error is None:
                raise outer
            try:
                raise error
            except Exception:
                raise outer from None
        except Exception as raised:
            error = raised
    assert error is not None
    return error


def hidden(*chain: Exception) -> Exception:
    """The artifact service's opaque error over a store error, with its context kept."""
    return wrapped(*chain, ArtifactUnavailable())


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
        hidden(OSError("dns")),
        # MinIO: an HTTP or socket fault becomes "private storage unavailable".
        hidden(ConnectionRefusedError(), BlobError("private storage unavailable")),
        hidden(RemoteDisconnected(), BlobError("private storage unavailable")),
        OperationalError("SELECT 1", {}, Exception("connection refused")),
    ],
    ids=["reset", "timeout", "hidden-os", "store-refused", "store-dropped", "database"],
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
        hidden(BlobError("object unavailable")),  # missing or corrupt object
        hidden(ValueError(), BlobError("artifact authentication failed")),
        ArtifactUnavailable(),  # no configured store
        IntegrityError("INSERT", {}, Exception("duplicate")),
        RuntimeError("unexpected"),
    ],
    ids=[
        "denied",
        "integrity-check",
        "missing-or-corrupt",
        "unauthenticated",
        "unconfigured",
        "constraint",
        "unknown",
    ],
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


def failed(cause: BaseException) -> ActivityError:
    error = ActivityError(
        "activity error",
        scheduled_event_id=1,
        started_event_id=2,
        identity="test",
        activity_type="t",
        activity_id="a",
        retry_state=RetryState.TIMEOUT,
    )
    error.__cause__ = cause
    return error


def timed_out(kind: TimeoutType) -> ActivityError:
    return failed(ActivityTimeout("timeout", type=kind, last_heartbeat_details=[]))


@dataclass
class Stub:
    """A deterministic stand-in for the workflow runtime of one GoalWorkflow run."""

    handlers: dict[str, Any]
    # Patches absent from the history being replayed; every other patch is recorded.
    unpatched: frozenset[str] = frozenset()
    history: int = 100
    clock: datetime = field(default_factory=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    finished: list[str] = field(default_factory=list)
    instance: Any = None

    def run(self, monkeypatch) -> str:
        goal = str(uuid4())
        memo = Payload(
            metadata={"encoding": b"json/plain"}, data=f'"{start_command_id(goal)}"'.encode()
        )
        stub = self
        info = SimpleNamespace(
            workflow_id=f"goal:{goal}",
            start_time=self.clock,
            raw_memo={"start_command": memo},
            get_current_history_length=lambda: stub.history,
        )

        async def execute_activity(name, arg=None, **options):
            stub.calls.append((name, options))
            if name == "finish_goal":
                stub.finished.append(arg.reason)
                return "COMPLETED" if arg.reason == "VERIFY" else "FAILED"
            return await stub.handlers[name](stub)

        async def sleep(seconds, **_):
            stub.clock += timedelta(seconds=seconds)

        async def wait_condition(condition, timeout=None, **_):
            stub.clock += timedelta(seconds=timeout or 0)
            if "on_wait" in stub.handlers:
                await stub.handlers["on_wait"](stub)
            if not condition():
                raise TimeoutError

        monkeypatch.setattr(workflow, "execute_activity", execute_activity)
        monkeypatch.setattr(workflow, "sleep", sleep)
        monkeypatch.setattr(workflow, "wait_condition", wait_condition)
        monkeypatch.setattr(workflow, "now", lambda: stub.clock)
        monkeypatch.setattr(workflow, "patched", lambda patch: patch not in stub.unpatched)
        monkeypatch.setattr(workflow, "upsert_memo", lambda _memo: None)
        monkeypatch.setattr(workflow, "info", lambda: info)
        self.instance = gw.GoalWorkflow()
        return asyncio.run(self.instance.run(goal))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def approved(cancelled: bool = False) -> PlanSnapshot:
    return PlanSnapshot(
        1,
        [TaskRef("inspect", [], True, True)],
        cancelled=cancelled,
        action_id=str(uuid4()),
        action_state="APPROVED",
        action_version=2,
    )


def publishing(plan: PlanSnapshot, **handlers):
    async def load(stub):
        return plan

    async def recorded(_stub):
        return None

    return {"load_plan": load, "refresh_goal": load, "record_uncertainty": recorded, **handlers}


def outcomes(*results):
    """An Activity handler that answers or raises the given results in order."""
    queue = list(results)

    async def handler(_stub):
        result = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(result, BaseException):
            raise result
        return result

    return handler


NOT_STARTED = timed_out(TimeoutType.SCHEDULE_TO_START)
LOST = timed_out(TimeoutType.START_TO_CLOSE)


@pytest.mark.gate("P05-T06")
def test_missing_executor_worker_is_waited_for_not_reviewed(monkeypatch):
    stub = Stub(publishing(approved(), execute_action=outcomes(*[NOT_STARTED] * 40, "SUCCEEDED")))
    assert stub.run(monkeypatch) == "COMPLETED"
    assert stub.finished == ["VERIFY"]
    names = stub.names()
    # Forty unanswered dispatches over hours: never an uncertain send, never a read.
    assert names.count("execute_action") == 41
    assert "record_uncertainty" not in names and "reconcile_action" not in names
    sends = [options for name, options in stub.calls if name == "execute_action"]
    assert {options["schedule_to_start_timeout"] for options in sends} == {gw.EXECUTOR_START}
    assert stub.clock - datetime(2026, 1, 1, tzinfo=UTC) > timedelta(hours=2)


@pytest.mark.gate("P05-T06")
def test_owner_command_while_no_executor_reloads_and_cancels(monkeypatch):
    plans = [approved(), approved(cancelled=True)]

    async def load(_stub):
        return plans.pop(0) if len(plans) > 1 else plans[0]

    async def command(stub):
        stub.instance.command(str(uuid4()))

    stub = Stub(
        {
            **publishing(approved(), execute_action=outcomes(NOT_STARTED)),
            "load_plan": load,
            "refresh_goal": load,
            "on_wait": command,
        }
    )
    assert stub.run(monkeypatch) == "FAILED"
    assert stub.finished == ["CANCEL_REQUESTED"]
    assert stub.names().count("execute_action") == 1
    assert "record_uncertainty" not in stub.names()


@pytest.mark.gate("P05-T06")
def test_unperformed_reads_do_not_spend_the_reconciliation_budget(monkeypatch):
    reads = [*[NOT_STARTED] * (2 * len(gw.RECONCILE_BACKOFF)), "SUCCEEDED"]
    stub = Stub(
        publishing(approved(), execute_action=outcomes(LOST), reconcile_action=outcomes(*reads))
    )
    assert stub.run(monkeypatch) == "COMPLETED"
    assert stub.names().count("record_uncertainty") == 1
    assert stub.names().count("reconcile_action") == len(reads)


@pytest.mark.gate("P05-T06")
def test_unpatched_history_keeps_its_recorded_classification(monkeypatch):
    stub = Stub(
        publishing(
            approved(),
            execute_action=outcomes(NOT_STARTED),
            reconcile_action=outcomes(NOT_STARTED),
        ),
        unpatched=frozenset({gw.EXECUTOR_ADMISSION_PATCH}),
    )
    assert stub.run(monkeypatch) == "FAILED"
    assert stub.finished == ["REQUIRES_REVIEW"]
    names = stub.names()
    assert names.count("record_uncertainty") == 1
    assert names.count("reconcile_action") == len(gw.RECONCILE_BACKOFF)
    sends = [options for name, options in stub.calls if name == "execute_action"]
    assert sends[0]["schedule_to_start_timeout"] is None


def single_task():
    async def load(_stub):
        return PlanSnapshot(1, [TaskRef("inspect", [], True, True)])

    return {"load_plan": load, "refresh_goal": load}


@pytest.mark.gate("P04-T06")
def test_history_budget_ends_for_review_before_any_further_work(monkeypatch):
    stub = Stub(single_task(), history=gw.HISTORY_BUDGET)
    assert stub.run(monkeypatch) == "FAILED"
    assert stub.finished == ["REQUIRES_REVIEW"]
    assert stub.names() == ["finish_goal"]


@pytest.mark.gate("P04-T06")
def test_history_budget_applies_only_to_patched_histories(monkeypatch):
    stub = Stub(single_task(), history=gw.HISTORY_BUDGET, unpatched=frozenset({gw.HISTORY_PATCH}))
    assert stub.run(monkeypatch) == "COMPLETED"
    assert stub.names() == ["load_plan", "finish_goal"] and stub.finished == ["VERIFY"]


def waiting_past_the_limit(*, cancelled_after: bool = False):
    """An open question that would outlive the goal, so only the goal limit wakes it."""
    expires = int((datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=100)).timestamp() * 1000)
    plans = [
        PlanSnapshot(
            1,
            [TaskRef("inspect", [], True, False)],
            question_id=str(uuid4()),
            expires_at_ms=expires,
            decision="OPEN",
            wait_reason="QUESTION",
        )
    ]

    async def load(stub):
        plan = plans[0]
        if stub.clock >= datetime(2026, 1, 1, tzinfo=UTC) + gw.GOAL_LIMIT and cancelled_after:
            return PlanSnapshot(1, plan.tasks, cancelled=True)
        return plan

    return {"load_plan": load, "refresh_goal": load}


@pytest.mark.gate("P04-T06")
def test_goal_limit_ends_with_its_own_reason_not_an_owner_cancel(monkeypatch):
    stub = Stub(waiting_past_the_limit())
    assert stub.run(monkeypatch) == "FAILED"
    assert stub.finished == ["GOAL_LIMIT"]
    assert stub.clock - datetime(2026, 1, 1, tzinfo=UTC) == gw.GOAL_LIMIT
    assert "run_task" not in stub.names()


@pytest.mark.gate("P04-T06")
def test_owner_cancel_at_the_goal_limit_stays_a_cancel(monkeypatch):
    stub = Stub(waiting_past_the_limit(cancelled_after=True))
    stub.run(monkeypatch)
    assert stub.finished == ["CANCEL_REQUESTED"]


@pytest.mark.gate("P04-T06")
def test_goal_limit_reason_applies_only_to_patched_histories(monkeypatch):
    # A history recorded before the patch replays its original cancel-style finish.
    stub = Stub(waiting_past_the_limit(), unpatched=frozenset({gw.GOAL_LIMIT_PATCH}))
    stub.run(monkeypatch)
    assert stub.finished == ["CANCEL_REQUESTED"]
