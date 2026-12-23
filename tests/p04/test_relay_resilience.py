"""The relay survives unexpected errors without a Temporal service or a database."""

import asyncio
import logging
from types import SimpleNamespace
from uuid import uuid4

import pytest

from buddy.workflows import relay

pytestmark = [pytest.mark.unit, pytest.mark.chaos, pytest.mark.gate("P04-T10")]


def test_unexpected_delivery_error_is_transient_not_fatal(monkeypatch, caplog):
    finished = []

    async def finish(_engine, _claim, *, run_id, error):
        finished.append((run_id, error))
        return True

    async def broken(_claim):
        raise LookupError("private-codec-canary")

    monkeypatch.setattr(relay, "finish_claim", finish)
    worker = relay.Relay(engine=None, client=None)  # type: ignore[arg-type]
    monkeypatch.setattr(worker, "_start", broken)
    claim = SimpleNamespace(run_id=None, attempts=1, goal_id=uuid4(), command_id=uuid4())
    with caplog.at_level(logging.WARNING):
        assert asyncio.run(worker._deliver(claim)) == "TRANSIENT"  # type: ignore[arg-type]
        exhausted = SimpleNamespace(**{**vars(claim), "attempts": relay.MAX_DELIVERY_ATTEMPTS})
        assert asyncio.run(worker._deliver(exhausted)) == "EXHAUSTED"  # type: ignore[arg-type]
    # The claim is still settled within its bounded budget, and nothing private is logged.
    assert finished == [(None, "TRANSIENT"), (None, "EXHAUSTED")]
    assert "LookupError" in caplog.text and "private-codec-canary" not in caplog.text


def test_relay_loop_survives_unexpected_iteration_errors(monkeypatch, caplog):
    events = []

    class Stop(BaseException):
        pass

    class Reconciler:
        def __init__(self, *_args, **_kwargs):
            pass

        async def poll(self):
            events.append("poll")
            if len(events) == 1:
                raise KeyError("private-canary")

    class Worker:
        def __init__(self, *_args, **_kwargs):
            pass

        async def deliver_one(self):
            events.append("deliver")
            if events.count("deliver") == 1:
                raise RuntimeError("private-canary")
            raise Stop

    class Engine:
        async def dispose(self):
            events.append("disposed")

    async def connect(_address):
        return object()

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(relay, "local_process", lambda _user: (SimpleNamespace(url=str), "", "q"))
    monkeypatch.setattr(relay.Client, "connect", connect)
    monkeypatch.setattr(relay, "create_async_engine", lambda *_a, **_k: Engine())
    monkeypatch.setattr(relay, "FinalizationReconciler", Reconciler)
    monkeypatch.setattr(relay, "Relay", Worker)
    monkeypatch.setattr(relay.asyncio, "sleep", no_wait)
    with caplog.at_level(logging.WARNING), pytest.raises(Stop):
        asyncio.run(relay._run(False))
    assert events == ["poll", "poll", "deliver", "poll", "deliver", "disposed"]
    assert "private-canary" not in caplog.text
