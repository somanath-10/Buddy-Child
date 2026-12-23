"""Launcher failure classification and orphan reaping, without a container engine."""

import asyncio
import os
import stat
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from temporalio.exceptions import ApplicationError

import buddy.workflows.runtime as rt
from common.runtime_fixture import (
    DEFINITE_SANDBOX_FAILURES,
    OUTPUT_MAX_BYTES,
    SandboxError,
    fixture_spec,
)
from fixture_launcher import docker as launcher

pytestmark = [pytest.mark.unit, pytest.mark.security]

ATTEMPT = SimpleNamespace(id=uuid4(), fence=1)


def spec(seconds: int = 20) -> SimpleNamespace:
    return SimpleNamespace(
        timeout_seconds=seconds, deadline=datetime.now(UTC) + timedelta(seconds=seconds)
    )


@pytest.mark.gate("P06-T05")
@pytest.mark.parametrize(
    ("code", "definite"),
    [
        *((code, True) for code in sorted(DEFINITE_SANDBOX_FAILURES)),
        ("FIXTURE_CLEANUP_UNCONFIRMED", False),
        ("FIXTURE_ENGINE_FAILED", False),
        ("FIXTURE_CONTAINER_INVALID", False),
        ("FIXTURE_UNKNOWN_INSTANCE", False),
    ],
)
@pytest.mark.parametrize("stage", ["builder", "independent"])
def test_definite_launcher_codes_are_failed_attempts(monkeypatch, code, definite, stage):
    async def live(*_args):
        return True

    async def refused(*_args):
        raise SandboxError(code)

    class Runner:
        async def run(self, _spec):
            if stage == "builder":
                raise SandboxError(code)
            return object()

    monkeypatch.setattr(rt, "_pulse", live)
    monkeypatch.setattr(rt, "verify_independently", refused)
    run = rt.RuntimeDispatch(Runner(), sandbox=None).run  # type: ignore[arg-type]
    if definite:
        # None is the ordinary failed attempt that Tasks records.
        assert asyncio.run(run(None, None, ATTEMPT, spec())) is None  # type: ignore[arg-type]
    else:
        with pytest.raises(ApplicationError) as raised:
            asyncio.run(run(None, None, ATTEMPT, spec()))  # type: ignore[arg-type]
        assert (raised.value.message, raised.value.type) == ("RUNTIME_UNCONFIRMED", "SANDBOX")
        assert not raised.value.non_retryable and raised.value.__cause__ is None


FAKE_DOCKER = """#!/bin/sh
dir=$(dirname "$0")
echo "$*" >> "$dir/calls"
case "$1" in
  ps) cat "$dir/rows" ;;
  rm) case "$3" in $(cat "$dir/fail")) exit 1 ;; esac ;;
esac
"""


@pytest.fixture
def fake_engine(tmp_path, monkeypatch):
    script = tmp_path / "docker"
    script.write_text(FAKE_DOCKER)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "fail").write_text("none")
    (tmp_path / "calls").write_text("")
    (tmp_path / "rows").write_text("")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    sandbox = launcher.DockerSandbox()
    sandbox._digest = "a" * 64
    return sandbox, tmp_path


def removals(folder) -> int:
    return (folder / "calls").read_text().count("rm --force")


@pytest.mark.gate("P06-T05")
def test_failed_container_removal_is_never_a_definite_failure(fake_engine):
    _, folder = fake_engine

    async def release(outcome):
        async def create():
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        await launcher._release(asyncio.ensure_future(create()))

    asyncio.run(release("c" * 64))
    assert removals(folder) == 1
    (folder / "fail").write_text("c" * 64)
    with pytest.raises(SandboxError, match="^FIXTURE_CLEANUP_UNCONFIRMED$"):
        asyncio.run(release("c" * 64))
    # A create that may have reached the engine leaves its container unconfirmed.
    with pytest.raises(SandboxError, match="^FIXTURE_CLEANUP_UNCONFIRMED$"):
        asyncio.run(release(SandboxError("FIXTURE_TIMEOUT")))
    # Refused before any engine call: nothing exists and nothing is removed.
    asyncio.run(release(SandboxError("FIXTURE_UNKNOWN_OPERATION")))
    assert removals(folder) == 2
    assert "FIXTURE_CLEANUP_UNCONFIRMED" not in DEFINITE_SANDBOX_FAILURES


@pytest.mark.gate("P06-T05")
def test_launch_after_a_failed_reap_is_unconfirmed(fake_engine):
    sandbox, folder = fake_engine
    pinned = fixture_spec("Builder", sandbox.image_digest)
    future = time.time_ns() // 1_000_000 + 600_000
    older = f"{9:064x} {launcher._name(pinned)} 0 {future}\n"
    (folder / "rows").write_text(older)
    (folder / "fail").write_text(f"{9:064x}")
    with pytest.raises(SandboxError, match="^FIXTURE_CLEANUP_UNCONFIRMED$"):
        asyncio.run(sandbox.run(pinned))
    assert "create" not in (folder / "calls").read_text()


def row(index: int, name: str, fence: int, until_ms: int) -> str:
    return f"{index:064x} {name} {fence} {until_ms}\n"


def other(index: int) -> str:
    return f"buddy-p06-{index:032x}-{index:032x}"


@pytest.mark.gate("P06-T05")
def test_reap_lists_every_build_and_recovers_many_orphans(fake_engine):
    sandbox, folder = fake_engine
    current = fixture_spec("Builder", sandbox.image_digest, fence=2)
    now = time.time_ns() // 1_000_000
    future = now + 600_000
    rows = [row(i, other(i), 1, now - 1) for i in range(1, 301)]  # expired orphans
    rows.append(row(900, other(900), 1, future))  # another task, still live
    rows.append(row(901, launcher._name(current), 1, future))  # older fence of this task
    rows.append(row(902, launcher._name(current), 2, future))  # this very fence
    (folder / "rows").write_text("".join(rows))
    assert len("".join(rows)) > OUTPUT_MAX_BYTES  # the old cap failed every launch
    (folder / "fail").write_text(f"{7:064x}")  # that orphan's own launcher removed it first

    assert asyncio.run(sandbox.reap(current)) == 300  # 299 orphans plus the older fence
    calls = (folder / "calls").read_text().splitlines()
    listing = calls[0].split()
    # Older images and fixture sources carry the same profile key.
    assert f"label={launcher._PROFILE}" in listing and not any("ancestor" in a for a in listing)
    assert f"rm --force {900:064x}" not in calls and f"rm --force {902:064x}" not in calls

    # This task's own older fence must still be removed strictly.
    (folder / "rows").write_text(row(901, launcher._name(current), 1, future))
    (folder / "fail").write_text(f"{901:064x}")
    with pytest.raises(SandboxError, match="^FIXTURE_ENGINE_FAILED$"):
        asyncio.run(sandbox.reap(current))
