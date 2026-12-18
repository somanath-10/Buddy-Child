"""Deterministic test-only terminal histories; no I/O, secrets or target work."""

from temporalio import workflow
from temporalio.exceptions import ApplicationError

from buddy.workflows.contracts import (
    FINALIZATION_MEMO,
    FINALIZATION_UNCONFIRMED,
    START_COMMAND_MEMO,
    WORKFLOW_NAME,
)


@workflow.defn(name=WORKFLOW_NAME)
class FixtureRun:
    """Synthetic close events only; never dispatch an Activity from this fixture."""

    def __init__(self) -> None:
        self.mode = ""

    @workflow.signal
    def close(self, mode: str) -> None:
        self.mode = mode

    @workflow.run
    async def run(self, goal: str) -> str:
        await workflow.wait_condition(lambda: bool(self.mode))
        if self.mode == "failed":
            raise ApplicationError("FIXTURE_FAILED", non_retryable=True)
        if self.mode == "foreign":
            workflow.upsert_memo({START_COMMAND_MEMO: "other-command"})
        if self.mode != "missing":
            workflow.upsert_memo({FINALIZATION_MEMO: FINALIZATION_UNCONFIRMED})
        return "COMPLETED" if self.mode == "wrong-result" else "REQUIRES_REVIEW"
