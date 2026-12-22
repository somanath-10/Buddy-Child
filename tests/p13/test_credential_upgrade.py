"""An installation created before a new service role can still start."""

import json
import os
import shlex
import subprocess
import sys

import pytest
from conftest import run
from test_signal_desk_launcher import launcher

pytestmark = [pytest.mark.unit, pytest.mark.gate("P13-T06")]
ADDED = "BUDDY_LOCAL_RETENTION_PASSWORD"


def test_existing_installation_gains_only_the_new_role_password(tmp_path, monkeypatch):
    entry = launcher()
    desk = entry.Desk("buddy-signal-desk-0123456789", 8021, 4173)
    path = tmp_path / "local.env"
    entry.create(path)
    old = "".join(
        line for line in path.read_text().splitlines(keepends=True) if not line.startswith(ADDED)
    )
    path.write_text(old)

    def volumes(*args, **kwargs):
        raise AssertionError("an additive upgrade does not need the volume check")

    monkeypatch.setattr(subprocess, "check_output", volumes)
    entry.prepare_credentials(path, desk, {})
    upgraded = path.read_text()
    assert upgraded.startswith(old) and upgraded[len(old) :].startswith(ADDED + "=")
    assert entry.complete_credentials(path) and path.stat().st_mode & 0o077 == 0
    entry.prepare_credentials(path, desk, {})
    assert path.read_text() == upgraded


def test_upgrade_never_hides_a_missing_original_key(tmp_path, monkeypatch):
    entry = launcher()
    desk = entry.Desk("buddy-signal-desk-0123456789", 8021, 4173)
    path = tmp_path / ".env"
    entry.create(path)
    kept = [
        line
        for line in path.read_text().splitlines()
        if not line.startswith((ADDED, "BUDDY_LOCAL_POSTGRES_PASSWORD"))
    ]
    path.write_text("\n".join(kept))
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: "owned-postgres")
    with pytest.raises(ValueError, match="restore the original"):
        entry.prepare_credentials(path, desk, {})
    assert path.read_text() == "\n".join(kept)


@pytest.mark.security
def test_cleanup_service_is_hardened_and_holds_only_its_own_credential(tmp_path):
    path = tmp_path / "local.env"
    run([sys.executable, "scripts/local_env.py", str(path)])
    compose = [
        *shlex.split(os.getenv("COMPOSE", "docker compose")),
        "-f",
        "infrastructure/compose/compose.yml",
        "--env-file",
        str(path),
        "--profile",
        "workflow",
    ]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BUDDY_", "COMPOSE_"))}
    services = json.loads(run([*compose, "config", "--format", "json"], env=env))["services"]
    service = services["retention"]
    assert service["read_only"] and "ALL" in service["cap_drop"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert not service.get("ports") and not service.get("volumes")
    assert set(service["networks"]) == {"database"}
    assert service["environment"]["BUDDY_DB_USER"] == "buddy_retention_service"
    secret = service["environment"]["BUDDY_DB_PASSWORD"]
    assert len(secret) == 64
    holders = {name for name, value in services.items() if secret in json.dumps(value)}
    assert holders == {"migrate", "retention"}
    assert services["api"]["environment"]["BUDDY_TRUSTED_PROXY_NETWORKS"] == ""
