"""Local host-only engine adapter for the sealed calc fixture, not a command runner."""

import asyncio
import io
import os
import re
import tarfile
import time
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

from common.runtime_fixture import OUTPUT_MAX_BYTES, RunTaskSpec, SandboxError, SandboxReport
from common.strict_json import decode_json

_BASE = "python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2"
_CONTEXT = Path(__file__).resolve().parents[2] / "infrastructure" / "sandbox-images"
_FILES = ("Dockerfile", "fixture-readme.txt", "calc.py", "checks.py", "fixture.py", "solved.py")
_SOURCE = "64d528addb0bcf4de03bbe19d7f6da48b932413c3e53c1a6749beb6b07754919"
_PROFILE = "org.buddy.p06.calc"
_HASH = re.compile("[a-f0-9]{64}")
SANDBOX_SLOTS = 4
# Engine metadata, not sandbox output: room for several thousand labelled rows.
_LIST_MAX_BYTES = 1_048_576
# _create refusals raised before it calls the engine: no container can exist.
_BEFORE_ENGINE = frozenset({"FIXTURE_BAD_PIN", "FIXTURE_UNKNOWN_OPERATION"})


class _Check(StrEnum):
    """Non-agent, fixed diagnostic fixtures; no source, paths or arguments."""

    PATHS = "paths"
    LIMITS = "limits"
    OVERFLOW = "overflow"
    PAUSE = "pause"


def _context() -> bytes:
    """Send only reviewed file bytes, never a checkout, symlink or caller's credentials."""
    manifest = sha256()
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        for name in _FILES:
            file = _CONTEXT / name
            if file.is_symlink() or not file.is_file() or file.stat().st_size > 32768:
                raise SandboxError("FIXTURE_SOURCE_INVALID")
            data = file.read_bytes()
            manifest.update(name.encode() + sha256(data).digest())
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    if manifest.hexdigest() != _SOURCE:
        raise SandboxError("FIXTURE_SOURCE_MISMATCH")
    return payload.getvalue()


async def _engine(
    *args: str,
    payload: bytes | None = None,
    timeout: float = 5,
    attached: bool = False,
    max_bytes: int = OUTPUT_MAX_BYTES,
) -> bytes:
    # Only a local Unix socket. Empty CLI configuration also prevents Docker from
    # implicitly injecting host environment variables such as authenticated proxies.
    host = os.getenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    if not host.startswith("unix:///"):
        raise SandboxError("FIXTURE_REQUIRES_LOCAL_ENGINE")
    with TemporaryDirectory() as config:
        env = {"PATH": os.environ["PATH"], "DOCKER_HOST": host, "DOCKER_CONFIG": config}
        proc = await asyncio.create_subprocess_exec(
            "docker",
            *args,
            env=env,
            stdin=asyncio.subprocess.PIPE if payload else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT if attached else asyncio.subprocess.DEVNULL,
            limit=max_bytes,
        )
        try:
            async with asyncio.timeout(timeout):
                if payload is not None:
                    output, _ = await proc.communicate(payload)
                else:
                    assert proc.stdout is not None
                    try:
                        await proc.stdout.readexactly(max_bytes + 1)
                    except asyncio.IncompleteReadError as short:
                        output = short.partial
                    else:
                        raise SandboxError("FIXTURE_OUTPUT_LIMIT")
                if await proc.wait():
                    raise SandboxError("FIXTURE_ENGINE_FAILED")
                return output
        except TimeoutError:
            raise SandboxError("FIXTURE_TIMEOUT") from None
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.communicate()


async def _release(creating: asyncio.Task[str]) -> None:
    """Join cleanup even when deadline, heartbeat and caller cancel concurrently."""

    async def remove() -> None:
        try:
            cid = await creating
        except SandboxError as error:
            if str(error) in _BEFORE_ENGINE:
                return
            raise
        await _engine("rm", "--force", cid)

    cleanup = asyncio.create_task(remove())
    interrupted = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            interrupted = True
        except Exception:
            pass  # Classified below from the finished task, never passed on.
    if cleanup.exception() is not None:
        # A container may survive. The run's own error must not read as a definite failure.
        raise SandboxError("FIXTURE_CLEANUP_UNCONFIRMED")
    if interrupted:
        raise asyncio.CancelledError


def _name(spec: RunTaskSpec) -> str:
    return f"buddy-p06-{spec.project_id.hex}-{spec.logical_work_id.hex}"


def _report(spec: RunTaskSpec, raw: bytes) -> SandboxReport:
    try:
        obj = decode_json(raw)
        if (
            type(obj) is not dict
            or set(obj) != {"input", "output", "patch", "baseline", "post", "role"}
            or obj["role"] != spec.role.lower()
        ):
            raise ValueError
        patch = obj["patch"].encode("ascii")
        report = SandboxReport(
            input_digest=obj["input"],
            output_digest=obj["output"],
            patch_digest=sha256(patch).hexdigest(),
            patch=patch,
            image_digest=spec.image_digest,
            environment_digest=spec.environment_digest,
            spec_digest=spec.digest,
            baseline_exit_code=obj["baseline"],
            post_exit_code=obj["post"],
        )
        report.validate_reported(spec)
        return report
    except (AttributeError, RecursionError, TypeError, ValueError):
        raise SandboxError("FIXTURE_UNTRUSTED_OUTPUT") from None


class DockerSandbox:
    """Deployment explicitly builds once, pins the returned image ID into admitted work."""

    _digest: str

    def __init__(self, *, wrong_change: bool = False) -> None:
        # Host-only composition choice: the Builder makes one fixed wrong edit. It is never
        # part of a spec, a model proposal or a request, and it cannot produce a pass.
        self._wrong_change = wrong_change
        # One host fixture worker owns this launcher. Not a multi-host quota.
        self._slots = asyncio.BoundedSemaphore(SANDBOX_SLOTS)

    @classmethod
    async def build(cls, *, wrong_change: bool = False) -> Self:
        data = _context()
        # Require local base presence; runtime never pulls images or installs packages.
        await _engine("image", "inspect", "--format", "{{.Id}}", _BASE)
        raw = await _engine(
            "build", "--quiet", "--network=none", "--pull=false", "-", payload=data, timeout=90
        )
        digest = raw.decode("ascii").strip().removeprefix("sha256:")
        if not _HASH.fullmatch(digest):
            raise SandboxError("FIXTURE_IMAGE_INVALID")
        instance = cls(wrong_change=wrong_change)
        instance._digest = digest
        return instance

    @property
    def image_digest(self) -> str:
        return self._digest

    def _validate(self, spec: RunTaskSpec) -> None:
        if type(spec) is not RunTaskSpec or spec.image_digest != self.image_digest:
            raise SandboxError("FIXTURE_BAD_PIN")
        spec.validate()

    async def reap(self, spec: RunTaskSpec | None = None) -> int:
        """Recover expired orphans, and an older fence of just this logical task.

        Every launcher version labels its containers with the profile key, so a
        rebuilt image or a changed fixture source no longer hides older orphans.
        """
        if spec is not None:
            self._validate(spec)
        rows = await _engine(
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            f"label={_PROFILE}",
            "--format",
            '{{.ID}} {{.Names}} {{.Label "org.buddy.fence"}} {{.Label "org.buddy.until"}}',
            max_bytes=_LIST_MAX_BYTES,
        )
        removed = 0
        now = time.time_ns() // 1_000_000
        for row in rows.decode("ascii").splitlines():
            match = re.fullmatch(
                r"([a-f0-9]{64}) (buddy-p06-[a-f0-9]{32}-[a-f0-9]{32}) (\d{1,16}) (\d{1,13})", row
            )
            if not match:
                raise SandboxError("FIXTURE_UNKNOWN_INSTANCE")
            cid, name, fence, until = match.groups()
            expired = int(until) <= now
            if spec is None or name == _name(spec):
                if expired or (spec is not None and int(fence) < spec.fence):
                    await _engine("rm", "--force", cid)
                    removed += 1
            elif expired:
                # Another task's expired orphan. Its own launcher may be removing it at
                # the same moment, so a failed removal must not block this launch.
                try:
                    await _engine("rm", "--force", cid)
                except SandboxError:
                    continue
                removed += 1
        return removed

    async def _create(self, spec: RunTaskSpec, expires: float, check: _Check | None = None) -> str:
        self._validate(spec)
        builder = spec.role == "Builder"
        if check is not None and (type(check) is not _Check or not builder):
            raise SandboxError("FIXTURE_UNKNOWN_OPERATION")
        change = "wrong-change" if self._wrong_change else "builder"
        operation = check.value if check else (change if builder else "reviewer")
        workspace = (
            (
                "--tmpfs=/scratch:rw,noexec,nosuid,nodev,size=16m,nr_inodes=128,uid=65532,gid=65532,mode=0700",
            )
            if builder
            else ()
        )
        raw = await _engine(
            "create",
            "--pull=never",
            "--name",
            _name(spec),
            "--label",
            f"{_PROFILE}={_SOURCE}",
            "--label",
            f"org.buddy.attempt={spec.attempt_id.hex}",
            "--label",
            f"org.buddy.fence={spec.fence}",
            "--label",
            f"org.buddy.until={int(expires * 1000)}",
            "--user=65532:65532",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--network=none",
            "--ipc=none",
            "--cgroupns=private",
            "--log-driver=none",
            "--restart=no",
            "--pids-limit=32",
            "--memory=128m",
            "--memory-swap=128m",
            "--cpus=0.5",
            "--ulimit=nofile=128:128",
            "--ulimit=core=0:0",
            *workspace,
            f"sha256:{self.image_digest}",
            operation,
        )
        cid = raw.decode("ascii").strip()
        if not _HASH.fullmatch(cid):
            raise SandboxError("FIXTURE_CONTAINER_INVALID")
        return cid

    async def _execute(self, spec: RunTaskSpec, check: _Check | None = None) -> bytes:
        self._validate(spec)
        expires = min(time.time() + spec.timeout_seconds, spec.deadline.timestamp())
        if expires <= time.time():
            raise SandboxError("FIXTURE_TIMEOUT")
        try:
            async with asyncio.timeout(max(0.0, expires - time.time())):
                await self._slots.acquire()
        except TimeoutError:
            raise SandboxError("FIXTURE_TIMEOUT") from None
        try:
            try:
                await self.reap(spec)
            except SandboxError:
                # An older fence of this task may still be running.
                raise SandboxError("FIXTURE_CLEANUP_UNCONFIRMED") from None
            if expires <= time.time():
                raise SandboxError("FIXTURE_TIMEOUT")
            # Hold the launch slot through shielded cleanup, not just process creation.
            creating = asyncio.create_task(self._create(spec, expires, check))
            try:
                cid = await asyncio.shield(creating)
                remaining = expires - time.time()
                if remaining <= 0:
                    raise SandboxError("FIXTURE_TIMEOUT")
                return await _engine("start", "--attach", cid, timeout=remaining, attached=True)
            finally:
                await _release(creating)
        finally:
            self._slots.release()

    async def run(self, spec: RunTaskSpec) -> SandboxReport:
        raw = await self._execute(spec)
        if spec.deadline.timestamp() <= time.time():
            raise SandboxError("FIXTURE_TIMEOUT")
        return _report(spec, raw)
