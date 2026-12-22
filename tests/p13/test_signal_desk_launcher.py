"""Local-only launcher safety and scoped startup configuration."""

import json
import re
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
from conftest import ROOT


def launcher():
    spec = spec_from_file_location("signal_desk_local", ROOT / "scripts" / "signal_desk_local.py")
    assert spec is not None and spec.loader is not None
    mod = module_from_spec(spec)
    sys.modules[spec.name] = mod
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.pop(0)
    return mod


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
def test_launcher_retains_one_private_project_and_blocks_remote_context(
    tmp_path: Path, monkeypatch, record_property
):
    entry = launcher()
    state_dir = tmp_path / "signal-desk-owned"
    first = entry.state(state_dir, start=True, api_port=8021, web_port=4173)
    repeated = entry.state(state_dir, start=False, api_port=8501, web_port=8502)
    assert first == repeated and state_dir.stat().st_mode & 0o077 == 0
    assert first.api == "http://127.0.0.1:8021" and first.web == "http://127.0.0.1:4173"
    monkeypatch.setenv("DOCKER_CONTEXT", "untrusted-remote-test-name")
    monkeypatch.setenv("BUDDY_ADVICE_TOKEN", "ambient-test-marker")
    monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/disposable-test.sock")
    clean = entry.clean_env(first)
    assert "DOCKER_CONTEXT" not in clean and "BUDDY_ADVICE_TOKEN" not in clean
    assert clean["BUDDY_CONSOLE_ORIGIN"] == first.web
    assert clean["BUDDY_SHADOW_OBSERVER"] == "true"
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:1")
    with pytest.raises(ValueError, match="local Docker socket"):
        entry.clean_env(first)
    with pytest.raises(ValueError, match="invalid disposable"):
        entry.state(tmp_path / "bad-ports", start=True, api_port=4173, web_port=4173)
    record_property("launcher_remote_docker_attempts", 0)


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
def test_missing_credentials_require_a_verified_empty_project(tmp_path, monkeypatch):
    entry = launcher()
    desk = entry.Desk("buddy-signal-desk-0123456789", 8021, 4173)
    path = tmp_path / ".env"
    env = {"DOCKER_HOST": "unix:///tmp/synthetic.sock"}
    checked = []
    fake_volume_list = ["owned-postgres", OSError("unavailable"), ""]

    def volumes(command, **kwargs):
        assert kwargs["env"] is env
        checked.append(command)
        value = fake_volume_list.pop(0)
        if isinstance(value, OSError):
            raise value
        return value

    monkeypatch.setattr(subprocess, "check_output", volumes)
    for message in ("restore the original", "cannot check fixture volumes"):
        with pytest.raises(ValueError, match=message):
            entry.prepare_credentials(path, desk, env)
        assert not path.exists()
    entry.prepare_credentials(path, desk, env)
    assert path.is_file() and path.stat().st_mode & 0o077 == 0
    before = path.stat().st_mtime_ns
    entry.prepare_credentials(path, desk, env)
    assert path.stat().st_mtime_ns == before
    assert (
        checked
        == [
            [
                "docker",
                "volume",
                "ls",
                "--quiet",
                "--filter",
                "label=com.docker.compose.project=buddy-signal-desk-0123456789",
            ]
        ]
        * 3
    )


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
@pytest.mark.parametrize("shape", ["empty", "missing", "blank", "duplicate", "export"])
def test_damaged_credentials_are_never_replaced_for_retained_volumes(tmp_path, monkeypatch, shape):
    entry = launcher()
    desk = entry.Desk("buddy-signal-desk-0123456789", 8021, 4173)
    path = tmp_path / ".env"
    entry.create(path)
    lines = path.read_text().splitlines()
    key, _, value = lines[0].partition("=")
    if shape == "empty":
        lines = []
    elif shape == "missing":
        del lines[0]
    elif shape == "blank":
        lines[0] = key + "="
    elif shape == "duplicate":
        lines.append(lines[0])
    else:
        lines.append(f'export {key}="{value}"')
    damaged = "\n".join(lines)
    path.write_text(damaged)
    calls = []

    def volumes(command, **_):
        calls.append(command)
        return "owned-postgres"

    monkeypatch.setattr(subprocess, "check_output", volumes)
    with pytest.raises(ValueError, match="restore the original"):
        entry.prepare_credentials(path, desk, {})
    assert len(calls) == (1 if shape in {"empty", "missing"} else 0)
    assert path.read_text() == damaged


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
def test_retained_volumes_still_receive_new_volume_free_signing_keys(tmp_path, monkeypatch):
    entry = launcher()
    desk = entry.Desk("buddy-signal-desk-0123456789", 8021, 4173)
    path = tmp_path / ".env"
    entry.create(path)
    kept = [
        line
        for line in path.read_text().splitlines()
        if line.partition("=")[0]
        not in {"BUDDY_LEARNING_SIGNING_KEY", "BUDDY_LOCAL_ADVICE_SIGNING_KEY"}
    ]
    path.write_text("\n".join(kept) + "\n")

    def volumes(command, **_):
        pytest.fail("adding a response-signing key must not need a volume check")

    monkeypatch.setattr(subprocess, "check_output", volumes)
    entry.prepare_credentials(path, desk, {})
    assert entry.complete_credentials(path)
    assert path.read_text().splitlines()[: len(kept)] == kept


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
def test_empty_project_repairs_missing_keys_without_touching_unrelated_settings(
    tmp_path, monkeypatch
):
    entry = launcher()
    desk = entry.Desk("buddy-signal-desk-0123456789", 8021, 4173)
    path = tmp_path / ".env"
    original = "# Local notes\nLOCAL_TEST_SETTING='unrelated value'\n"
    path.touch(mode=0o600)
    path.write_text(original)
    calls = []

    def empty(command, **_):
        calls.append(command)
        return ""

    monkeypatch.setattr(subprocess, "check_output", empty)
    entry.prepare_credentials(path, desk, {})
    assert path.read_text().startswith(original)
    assert entry.complete_credentials(path)
    before = path.stat().st_mtime_ns
    entry.prepare_credentials(path, desk, {})
    assert path.stat().st_mtime_ns == before
    assert len(calls) == 1


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
def test_readiness_separates_observed_liveness_from_missing_and_unchecked_capabilities():
    entry = launcher()
    desk = entry.Desk("buddy-signal-desk-0123456789", 8021, 4173)
    samples = {
        "db": ("running", "healthy"),
        "edge": ("running", "healthy"),
        "api": ("running", "healthy"),
        "temporal": ("running", "healthy"),
        "relay": ("running", "healthy"),
        "worker": ("running", "healthy"),
        "executor": ("running", "starting"),
        "learning-feed": ("running", "healthy"),
        "child-db": ("running", "healthy"),
        "child-pull": ("running", ""),
    }

    def render():
        return "\n".join(
            f"{desk.project}|{service}|{process}|{health}"
            for service, (process, health) in samples.items()
        )

    report = entry.capability_snapshot(desk, render())
    caps = report["capability_checks"]
    assert caps["edge_liveness"] == caps["gateway_db_readiness"] == "checks_passed"
    assert caps["goal_orchestration"] == "checks_passed" and report["end_to_end"] == "not_run"
    assert caps["fake_execution"] == caps["learning_pull"] == "unchecked"
    assert report["services"]["child-pull"] == {"process": "running", "healthcheck": "unchecked"}
    assert caps["fake_notifications"] == "degraded"
    for sample in (("exited", "healthy"), ("running", "unhealthy")):
        samples["worker"] = sample
        caps = entry.capability_snapshot(desk, render())["capability_checks"]
        assert caps["goal_orchestration"] == "degraded"
        assert caps["gateway_db_readiness"] == "checks_passed"
    del samples["db"]
    caps = entry.capability_snapshot(desk, render())["capability_checks"]
    assert caps["edge_liveness"] == "checks_passed" and caps["gateway_db_readiness"] == "degraded"


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
def test_readiness_cli_is_scoped_read_only_and_never_passes_through_docker_output(
    tmp_path, monkeypatch, capsys
):
    entry = launcher()
    directory = tmp_path / "disposable-desk"
    desk = entry.state(directory, start=True, api_port=8123, web_port=4123)
    credentials = directory / ".env"
    credentials.touch(mode=0o600)
    monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/disposable-test.sock")
    monkeypatch.setattr(sys, "argv", ["launcher", "readiness", "--state-dir", str(directory)])
    marker = "synthetic-sensitive-marker"
    samples = iter(
        [
            f"{desk.project}|edge|running|healthy\n{desk.project}|{marker}|running|healthy",
            f"{desk.project}|edge|running|healthy\n{desk.project}|edge|running|healthy",
            f"another-project|edge|running|healthy\n{marker}",
            subprocess.TimeoutExpired([marker], 10),
        ]
    )

    def observations(command, **kwargs):
        assert command[-4:] == ["ps", "--all", "--format", entry._PS_FIELDS]
        assert command[command.index("-p") + 1] == desk.project
        assert kwargs["stderr"] == subprocess.DEVNULL and kwargs["timeout"] == 10
        result = next(samples)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(subprocess, "check_output", observations)
    for inventory, liveness in (
        ("observed", "checks_passed"),
        ("observed", "unchecked"),
        ("unavailable", "unchecked"),
        ("unavailable", "unchecked"),
    ):
        if inventory == "unavailable":
            with pytest.raises(SystemExit, match="2"):
                entry.main()
        else:
            entry.main()
        captured = capsys.readouterr()
        assert marker not in captured.out + captured.err
        outcome = json.loads(captured.out)
        assert outcome["inventory"] == inventory
        assert outcome["capability_checks"]["edge_liveness"] == liveness
    assert credentials.read_bytes() == b""


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
def test_readiness_can_require_named_checks_without_changing_default(tmp_path, monkeypatch, capsys):
    entry = launcher()
    directory = tmp_path / "disposable-desk"
    desk = entry.state(directory, start=True, api_port=8123, web_port=4123)
    (directory / ".env").touch(mode=0o600)
    monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/disposable-test.sock")
    calls = []

    def inventory(command, **_):
        calls.append(command)
        prefix = f"{desk.project}|"
        return "\n".join(
            prefix + row for row in ("edge|running|healthy", "db|running|healthy", "api|running|")
        )

    monkeypatch.setattr(subprocess, "check_output", inventory)

    def args(*flags):
        monkeypatch.setattr(
            sys, "argv", ["launcher", "readiness", "--state-dir", str(directory), *flags]
        )

    args()
    entry.main()
    report = capsys.readouterr().out
    args("--require-capability", "edge_liveness")
    entry.main()
    assert capsys.readouterr().out == report

    for required in ("gateway_db_readiness", "fake_notifications"):
        args("--require-capability", "edge_liveness", "--require-capability", required)
        with pytest.raises(SystemExit, match="1"):
            entry.main()
        assert capsys.readouterr().out == report

    args("--require-capability", "not-a-capability")
    with pytest.raises(SystemExit, match="2"):
        entry.main()
    monkeypatch.setattr(sys, "argv", ["launcher", "up", "--require-capability", "edge_liveness"])
    with pytest.raises(SystemExit, match="2"):
        entry.main()
    assert len(calls) == 4


def _compose_services() -> dict[str, str]:
    text = (ROOT / "infrastructure/compose/compose.yml").read_text()
    body = text.split("\nservices:\n", 1)[1].split("\nvolumes:\n", 1)[0]
    blocks = re.split(r"\n  (?=[a-z][a-z0-9-]*:\n)", "\n" + body)
    return {block.split(":", 1)[0].strip(): block for block in blocks if block.strip()}


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
def test_every_readiness_dependency_declares_a_healthcheck():
    # Without a healthcheck Docker reports no health, so readiness could never pass.
    services = _compose_services()
    entry = launcher()
    needed = {name for deps in entry._CAPABILITIES.values() for name in deps}
    assert needed <= set(services)
    assert sorted(name for name in needed if "\n    healthcheck:" not in services[name]) == []
