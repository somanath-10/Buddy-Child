"""Notifier lane supervision without a database: failures surface, idle lanes back off."""

import asyncio
from uuid import uuid4

import pytest

from buddy.notifier import worker as notifier
from buddy.notifier.worker import Claimed, NotifierWorker

pytestmark = [pytest.mark.unit]


class Idle(NotifierWorker):
    def __init__(self, failing=None):
        super().__init__(None, push=None, messaging=None)
        self.failing = failing
        self.calls = {"P0": 0, "P1": 0}

    async def claim(self, priority):
        self.calls[priority] += 1
        if priority == self.failing:
            raise RuntimeError("NOTIFIER_CLAIM_INVARIANT")
        return None


@pytest.mark.gate("P12-T06")
def test_unexpected_lane_failure_surfaces_as_documented_error():
    lanes = Idle(failing="P1")

    async def scenario():
        async with asyncio.timeout(2):
            await lanes.run(asyncio.Event())

    with pytest.raises(RuntimeError, match="NOTIFIER_CLAIM_INVARIANT"):
        asyncio.run(scenario())


@pytest.mark.gate("P12-T06")
def test_main_exits_cleanly_when_a_lane_fails(monkeypatch):
    async def failing(_check):
        await Idle(failing="P0").run(asyncio.Event())

    monkeypatch.setattr(notifier, "_run", failing)
    monkeypatch.setattr("sys.argv", ["notifier"])
    with pytest.raises(SystemExit, match="synthetic notifier unavailable"):
        notifier.main()


@pytest.mark.gate("P12-T10")
def test_idle_lanes_back_off_but_stay_responsive():
    lanes = Idle()

    async def scenario():
        stop = asyncio.Event()
        runner = asyncio.create_task(lanes.run(stop))
        await asyncio.sleep(1.5)
        stop.set()
        await asyncio.wait_for(runner, timeout=1)

    asyncio.run(scenario())
    # Unthrottled idle polling was about 20 claims per second per lane.
    assert all(2 <= calls <= 10 for calls in lanes.calls.values()), lanes.calls
    assert notifier._IDLE_POLL_MAX <= 0.5


class Refusing:
    async def dispatch(self, *_args):
        return "REFUSED"


@pytest.mark.gate("P12-T06")
def test_refused_dispatch_records_no_false_reason():
    item = Claimed(uuid4(), uuid4(), "messaging", uuid4(), "goal_completed", uuid4(), uuid4(), 1)
    finished = []

    class Worker(NotifierWorker):
        async def claim(self, priority):
            return item

        async def finish(self, claimed, outcome):
            finished.append(outcome)
            raise AssertionError("REFUSED must not be finished with another reason")

    worker = Worker(None, push=Refusing(), messaging=Refusing())
    result = asyncio.run(worker.once("P1"))
    assert result is not None and result.state == "REFUSED" and finished == []
