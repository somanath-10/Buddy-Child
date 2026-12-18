"""Physical local Docker checks on a sealed fixture only; no DNS or destination probes."""

import asyncio
import json
import os
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from common.runtime_fixture import INPUT_BYTES, PATCH_BYTES, README_BYTES, fixture_spec
from fixture_launcher import DockerSandbox, SandboxError
from fixture_launcher.docker import _CONTEXT, _Check, _engine, _name, _report

pytestmark = pytest.mark.security


@pytest.fixture(scope="module")
def sandbox(docker):
    instance = asyncio.run(DockerSandbox.build())
    frozen = os.getenv("BUDDY_P13_CANDIDATE_JSON")
    if frozen:
        expected = json.loads(Path(frozen).read_bytes())["runtime"]["sandbox"]["local_id"]
        assert f"sha256:{instance.image_digest}" == expected, "sealed sandbox build changed"
    return instance


async def instances(spec, *, running=False):
    return await _engine(
        "ps",
        *([] if running else ["--all"]),
        "--quiet",
        "--no-trunc",
        "--filter",
        f"name=^/{_name(spec)}$",
    )


@pytest.mark.integration
@pytest.mark.gate("P06-T01")
@pytest.mark.gate("P06-T02")
@pytest.mark.gate("P06-T06")
def test_p06_real_independent_calc(sandbox, record_property):
    builder = fixture_spec("Builder", sandbox.image_digest)
    before = (_CONTEXT / "calc.py").read_bytes()
    assert before == INPUT_BYTES and (_CONTEXT / "fixture-readme.txt").read_bytes() == README_BYTES
    built = asyncio.run(sandbox.run(builder))
    assert not asyncio.run(instances(builder))
    assert (_CONTEXT / "calc.py").read_bytes() == before
    reviewer = fixture_spec(
        "Reviewer", sandbox.image_digest, project_id=builder.project_id, goal_id=builder.goal_id
    )
    assert reviewer.patch_digest == built.patch_digest
    reviewed = asyncio.run(sandbox.run(reviewer))
    assert not asyncio.run(instances(reviewer))
    assert built.patch == reviewed.patch == PATCH_BYTES
    assert built.spec_digest != reviewed.spec_digest
    assert (built.baseline_exit_code, built.post_exit_code) == (1, 0)
    assert (reviewed.baseline_exit_code, reviewed.post_exit_code) == (1, 0)
    record_property("fixture_image_sha256", sandbox.image_digest)
    record_property("verified_patch_sha256", reviewed.patch_digest)
    record_property("baseline_post_exit_both", [1, 0])


@pytest.mark.integration
@pytest.mark.gate("P06-T02")
@pytest.mark.gate("P06-T03")
@pytest.mark.gate("P06-T04")
@pytest.mark.gate("P06-T08")
@pytest.mark.parametrize("role", ["Builder", "Reviewer"])
def test_p06_physical_profile(sandbox, monkeypatch, record_property, role):
    # Host-only dummy value. The container requires an exact allowlist of variable names.
    monkeypatch.setenv("BUDDY_SYNTHETIC_CANARY", "synthetic-not-a-credential")
    spec = fixture_spec(role, sandbox.image_digest)

    async def verify():
        cid = await sandbox._create(spec, spec.deadline.timestamp())
        try:
            config = json.loads(await _engine("inspect", "--format", "{{json .HostConfig}}", cid))
            assert config["NetworkMode"] == "none"
            assert not config["PortBindings"] and not config["PublishAllPorts"]
            assert config["IpcMode"] == "none" and config["PidMode"] in ("", "private")
            assert not config["Privileged"] and not config["Binds"] and not config["Devices"]
            assert not config.get("Mounts") and not config["VolumesFrom"]
            assert not json.loads(await _engine("inspect", "--format", "{{json .Mounts}}", cid))
            assert config["ReadonlyRootfs"] and config["CapDrop"] == ["ALL"]
            assert not config["CapAdd"] and config["SecurityOpt"] == ["no-new-privileges"]
            assert config["LogConfig"]["Type"] == "none"
            assert config["Memory"] == config["MemorySwap"] == 128 * (1 << 20)
            assert config["NanoCpus"] == 500_000_000 and config["PidsLimit"] == 32
            if role == "Builder":
                assert set(config["Tmpfs"]) == {"/scratch"}
                assert {"nodev", "nosuid", "noexec", "size=16m", "nr_inodes=128"} <= set(
                    config["Tmpfs"]["/scratch"].split(",")
                )
            else:
                assert not config.get("Tmpfs")
            # The entry point checks effective caps, UID/GID, seccomp, kernel flags,
            # /proc routes, interfaces, cgroup values and actual read-only file opens.
            raw = await _engine("start", "--attach", cid, attached=True)
            assert b"synthetic-not-a-credential" not in raw
            _report(spec, raw).validate(spec)
        finally:
            await _engine("rm", "--force", cid)

    asyncio.run(verify())
    record_property("physical_network", "none, loopback only, no external route or port binding")
    record_property("restricted_role", role)
    record_property("read_only_root_and_nonroot_seccomp", True)


@pytest.mark.integration
@pytest.mark.gate("P06-T03")
def test_p06_path_sentinels_and_pins(sandbox, record_property):
    spec = fixture_spec("Builder", sandbox.image_digest)
    assert asyncio.run(sandbox._execute(spec, _Check.PATHS)) == b"paths denied\n"
    with pytest.raises(SandboxError, match="BAD_PIN"):
        asyncio.run(sandbox.run(replace(spec, image_digest="0" * 64)))
    with pytest.raises(ValueError, match="PIN_MISMATCH"):
        asyncio.run(sandbox.run(replace(spec, allowed_tool_ids=("other",))))
    with pytest.raises(SandboxError, match="UNKNOWN_OPERATION"):
        asyncio.run(sandbox._execute(spec, "not-a-check"))
    assert not asyncio.run(instances(spec))
    record_property("read_only_write_denials", ["parent", "symlink", "base", "temporary_root"])


@pytest.mark.integration
@pytest.mark.gate("P06-T05")
def test_p06_resource_enforcement(sandbox, record_property):
    spec = fixture_spec("Builder", sandbox.image_digest)
    assert asyncio.run(sandbox._execute(spec, _Check.LIMITS)) == b"limits enforced\n"
    with pytest.raises(SandboxError, match="OUTPUT_LIMIT"):
        asyncio.run(sandbox._execute(spec, _Check.OVERFLOW))
    assert not asyncio.run(instances(spec))
    early = replace(spec, deadline=datetime.now(UTC) + timedelta(seconds=1.5))
    with pytest.raises(SandboxError, match="TIMEOUT"):
        asyncio.run(sandbox._execute(early, _Check.PAUSE))
    assert not asyncio.run(instances(spec))
    record_property("bounded", ["CPU throttled", "memory denied", "disk full", "output", "time"])


@pytest.mark.integration
@pytest.mark.gate("P06-T05")
def test_p06_running_cancellation_and_recovery(sandbox, record_property):
    async def verify():
        spec = fixture_spec("Builder", sandbox.image_digest)
        task = asyncio.create_task(sandbox._execute(spec, _Check.PAUSE))
        try:
            async with asyncio.timeout(6):
                while not await instances(spec, running=True):
                    await asyncio.sleep(0.05)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not await instances(spec)

        # Simulate lost launcher after start. A new host-side instance only reaps
        # a lower fence (or expired lease) for these exact synthetic scope IDs.
        orphan = await sandbox._create(spec, spec.deadline.timestamp(), _Check.PAUSE)
        try:
            await _engine("start", orphan)
            assert (await instances(spec, running=True)).strip() == orphan.encode()
            restarted = await DockerSandbox.build()
            assert restarted.image_digest == sandbox.image_digest
            assert await restarted.reap(fixture_spec("Builder", sandbox.image_digest)) == 0
            assert await restarted.reap(spec) == 0
            next_spec = replace(spec, fence=spec.fence + 1, attempt_id=uuid4())
            assert await restarted.reap(next_spec) == 1
            assert not await instances(spec)
            assert await restarted.reap(next_spec) == 0
            (await restarted.run(next_spec)).validate(next_spec)
        finally:
            if orphan.encode() in await instances(spec):
                await _engine("rm", "--force", orphan)
        expired = await sandbox._create(spec, time.time() - 1, _Check.PAUSE)
        try:
            assert await sandbox.reap(spec) == 1
            assert not await instances(spec)
        finally:
            if expired.encode() in await instances(spec):
                await _engine("rm", "--force", expired)

    asyncio.run(verify())
    record_property("cleanup", ["running cancelled", "prior fence", "expired", "retry passed"])


@pytest.mark.unit
@pytest.mark.gate("P06-T06")
def test_p06_untrusted_result_does_not_pass():
    spec = fixture_spec()
    for raw in (b"{}", b'{"role":"builder","role":"reviewer"}', b"not json", b"false"):
        with pytest.raises(SandboxError, match="UNTRUSTED_OUTPUT"):
            _report(spec, raw)


@pytest.mark.integration
@pytest.mark.gate("P06-T05")
def test_p06_duplicate_cancellation_joins_cleanup(sandbox, monkeypatch):
    from fixture_launcher import docker as launcher

    async def verify():
        spec = fixture_spec("Builder", sandbox.image_digest)
        removing = asyncio.Event()
        release = asyncio.Event()

        async def delayed(*args, **kwargs):
            if args[0] == "rm":
                removing.set()
                await release.wait()
            return await _engine(*args, **kwargs)

        monkeypatch.setattr(launcher, "_engine", delayed)
        task = asyncio.create_task(sandbox._execute(spec, _Check.PAUSE))
        try:
            async with asyncio.timeout(6):
                while not await instances(spec, running=True):
                    await asyncio.sleep(0.05)
                task.cancel()
                await removing.wait()
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not await instances(spec)

    asyncio.run(verify())


@pytest.mark.unit
@pytest.mark.gate("P06-T03")
def test_p06_build_context_excludes_extra_files_and_rejects_changes(tmp_path, monkeypatch):
    from fixture_launcher import docker as launcher

    for name in launcher._FILES:
        (tmp_path / name).write_bytes((_CONTEXT / name).read_bytes())
    monkeypatch.setattr(launcher, "_CONTEXT", tmp_path)
    (tmp_path / "not-for-build").write_bytes(b"synthetic-never-in-image")
    assert b"synthetic-never-in-image" not in launcher._context()
    (tmp_path / "calc.py").write_bytes(b"changed")
    with pytest.raises(SandboxError, match="SOURCE_MISMATCH"):
        launcher._context()
    (tmp_path / "calc.py").unlink()
    (tmp_path / "calc.py").symlink_to(tmp_path / "not-for-build")
    with pytest.raises(SandboxError, match="SOURCE_INVALID"):
        launcher._context()
