"""P05 fixture store and process boundary, exercised without live credentials."""

import ast
import asyncio
import json
import os
import secrets
import shlex
import sys
from hashlib import sha256
from uuid import uuid4

import psycopg
import pytest
from conftest import ROOT, connect, run, workflow_auth
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import URL

from buddy.gateway.app import create_app
from integrations.fake_provider import FakeMode, FakeProvider, ProviderResult, ProviderState

pytestmark = [pytest.mark.security, pytest.mark.gate("P05-T07")]


@pytest.mark.unit
def test_p05_t07_executor_only_imports_adapter():
    src = ROOT / "src"
    for module in src.rglob("*.py"):
        if module.is_relative_to(src / "executor") or module.is_relative_to(
            src / "integrations/fake_provider"
        ):
            continue
        modules = set()
        for node in ast.walk(ast.parse(module.read_text())):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                modules.update(f"{node.module}.{alias.name}" for alias in node.names)
        assert not any(name.startswith("integrations.fake_provider") for name in modules), module


@pytest.mark.unit
def test_p05_t07_secret_port_denies_wrong_process_and_nonlocal_settings(monkeypatch, caplog):
    secret = secrets.token_hex(32)
    for key, value in {
        "BUDDY_ENV": "test",
        "BUDDY_DB_HOST": "127.0.0.1",
        "BUDDY_DB_NAME": "buddy_dev",
        "BUDDY_DB_USER": "buddy_executor_service",
        "BUDDY_DB_PASSWORD": secrets.token_hex(32),
        "BUDDY_LOCAL_FAKE_PROVIDER_PASSWORD": secret,
        "BUDDY_ENABLE_FAKE_EXECUTOR": "1",
    }.items():
        monkeypatch.setenv(key, value)
    assert secret not in repr(FakeProvider.from_env())
    for key, value in (
        ("BUDDY_ENV", "pilot"),
        ("BUDDY_ENABLE_FAKE_EXECUTOR", "0"),
        ("BUDDY_DB_USER", "buddy_gateway"),
        ("BUDDY_DB_USER", "buddy_workflow_worker"),
        ("BUDDY_DB_USER", "buddy_workflow_relay"),
        ("BUDDY_DB_USER", "buddy_learner"),
        ("BUDDY_DB_USER", "buddy_sandbox"),
        ("BUDDY_DB_PASSWORD", secret),
        ("BUDDY_FAKE_ADAPTERS", "false"),
        ("BUDDY_PROTECTED_WRITES", "true"),
        ("BUDDY_LOCAL_FAKE_PROVIDER_PASSWORD", ""),
    ):
        with monkeypatch.context() as ctx:
            ctx.setenv(key, value)
            with pytest.raises(RuntimeError, match="FAKE_PROVIDER_DISABLED"):
                FakeProvider.from_env()
    url = URL.create(
        "postgresql",
        username="buddy_fake_provider",
        password=secret,
        host="127.0.0.1",
        database="buddy_dev",
    )
    for invalid in (
        url.set(username="buddy_gateway"),
        url.set(host="outside.invalid"),
        url.set(database="production"),
        url.set(query={"host": "outside.invalid"}),
        f"invalid-{secret}",
    ):
        with pytest.raises(ValueError, match="INVALID_FAKE_PROVIDER_CREDENTIAL") as error:
            FakeProvider(invalid)
        assert secret not in str(error.value)
    assert secret not in caplog.text


@pytest.mark.integration
def test_p05_t07_compose_opt_in_and_runtime_secret_partition(docker, tmp_path, record_property):
    env = {
        key: val for key, val in os.environ.items() if not key.startswith(("BUDDY_", "COMPOSE_"))
    }
    env_file = tmp_path / "stack.env"
    run([sys.executable, "scripts/local_env.py", str(env_file)], env=env)
    assert env_file.stat().st_mode & 0o077 == 0
    args = [
        *shlex.split(os.getenv("COMPOSE", "docker compose")),
        "-f",
        "infrastructure/compose/compose.yml",
        "--env-file",
        str(env_file),
    ]
    default = run([*args, "--profile", "workflow", "config", "--services"], env=env).splitlines()
    assert "executor" not in default
    config = json.loads(
        run(
            [
                *args,
                "--profile",
                "workflow",
                "--profile",
                "fake-executor",
                "config",
                "--format",
                "json",
            ],
            env=env,
        )
    )
    services = config["services"]
    executor = services["executor"]
    assert executor["command"] == ["python", "-m", "executor.worker"]
    assert executor["read_only"] and "ALL" in executor["cap_drop"]
    assert not executor.get("ports") and not executor.get("volumes")
    assert set(executor["networks"]) == {"database", "workflow"}
    assert all(config["networks"][net]["internal"] for net in executor["networks"])
    settings = executor["environment"]
    assert settings["BUDDY_DB_USER"] == "buddy_executor_service"
    assert settings["BUDDY_ENABLE_FAKE_EXECUTOR"] == "1"
    assert services["worker"]["environment"]["BUDDY_WORKFLOW_FAKE_PUBLISH"] == "false"
    assert services["migrate"]["environment"]["BUDDY_P05_FIXTURES"] == "false"
    credentials = {settings["BUDDY_LOCAL_FAKE_PROVIDER_PASSWORD"], settings["BUDDY_DB_PASSWORD"]}
    assert len(credentials) == 2 and all(len(value) >= 32 for value in credentials)
    for name, service in services.items():
        if name not in {"migrate", "executor"}:  # Bootstrap provisions SCRAM verifiers.
            if any(secret in json.dumps(service) for secret in credentials):
                pytest.fail(f"unexpected fake provider/executor credential in {name}")
    record_property("executor_host_ports", 0)
    record_property("executor_internal_networks", 2)
    record_property("provider_runtime_credential_holders", ["executor"])


@pytest.mark.integration
def test_p05_t07_provider_store_acl_and_direct_requests(action_database, caplog, record_property):
    fixture = action_database
    direct = (fixture.gateway, fixture.worker, fixture.relay, fixture.executor)
    for config in direct:
        with connect(config, autocommit=True) as db:
            for query in (
                "SET ROLE buddy_fake_provider",
                "SELECT * FROM pg_catalog.pg_authid",
                "SELECT * FROM fake_provider.effects",
                "INSERT INTO fake_provider.effects DEFAULT VALUES",
                "INSERT INTO fake_provider.no_effect DEFAULT VALUES",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    db.execute(query)
    with connect(fixture.admin, autocommit=True) as db:
        for role in (
            "buddy_runtime",
            "buddy_sandbox",
            "buddy_learner",
            "buddy_model_gateway_owner",
        ):
            db.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute("INSERT INTO fake_provider.effects DEFAULT VALUES")
            db.execute("RESET ROLE")
    with connect(fixture.provider, autocommit=True) as db:
        for query in (
            "SELECT * FROM policy.settings",
            "SELECT * FROM executor.action_ledger",
            "DELETE FROM fake_provider.effects",
            "UPDATE fake_provider.no_effect SET fence=fence+1",
            "SET ROLE buddy_executor_service",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(query)
    with TestClient(create_app(fixture.settings, fixture.gateway)) as client:
        action = str(uuid4())
        for path in (
            f"/api/v1/actions/{action}/execute",
            "/internal/v1/executor/execute",
            "/api/v1/executor/reconcile",
        ):
            response = client.post(path, json={"action_id": action}, headers=workflow_auth(fixture))
            assert response.status_code == 404
    with connect(fixture.admin) as db:
        assert db.execute("SELECT count(*) FROM fake_provider.effects").fetchone() == (0,)
    broken = FakeProvider(
        fixture.provider.url().set(password=fixture.gateway.password.get_secret_value())
    )
    with pytest.raises(RuntimeError, match="FAKE_PROVIDER_UNAVAILABLE") as error:
        asyncio.run(broken.check())
    for config in (*direct, fixture.provider):
        if config.password.get_secret_value() in caplog.text + repr(error.value) + repr(broken):
            pytest.fail("credential disclosed in logs or diagnostics")
    record_property("runtime_roles_denied_direct_effect", len(direct) + 4)
    record_property("authenticated_direct_execute_or_reconcile_404", 3)
    record_property("unauthorized_effects", 0)


@pytest.mark.integration
@pytest.mark.gate("P05-T05")
@pytest.mark.gate("P05-T06")
def test_p05_provider_proofs_are_exact_and_fenced(action_database, record_property):
    url = action_database.provider.url()
    provider = FakeProvider(url)
    action_id = uuid4()
    target = "demo-a"
    digest = sha256(b"synthetic-action").hexdigest()
    marker = (action_id, target, digest)
    expected = sha256(f"fake_publish:v1\0{action_id}\0{target}\0{digest}".encode()).hexdigest()

    async def exercise():
        await provider.check()
        assert (await provider.reconcile(*marker, 1)).state == ProviderState.UNKNOWN
        for mode, fence, state in (
            (FakeMode.DEFINITE_FAILURE, 1, ProviderState.DEFINITE_FAILURE),
            (FakeMode.TIMEOUT_BEFORE_EFFECT, 2, ProviderState.UNKNOWN),
        ):
            result = await FakeProvider(url, mode).execute(*marker, fence)
            assert result == ProviderResult(state)
            assert (await provider.reconcile(*marker, fence)).state == ProviderState.ABSENT
            assert (await provider.execute(*marker, fence)).state == ProviderState.DEFINITE_FAILURE
        assert (await provider.execute(*marker, 1)).state == ProviderState.AMBIGUOUS
        assert (await provider.reconcile(*marker, 3)).state == ProviderState.UNKNOWN
        assert (
            await provider.execute(action_id, "demo-b", digest, 3)
        ).state == ProviderState.AMBIGUOUS
        lost = await FakeProvider(url, FakeMode.COMMIT_THEN_TIMEOUT).execute(*marker, 3)
        assert lost == ProviderResult(ProviderState.UNKNOWN)
        receipt = ProviderResult(ProviderState.SUCCEEDED, expected)
        assert await provider.reconcile(*marker, 3) == receipt
        assert await provider.execute(*marker, 3) == receipt
        mismatch = await provider.reconcile(action_id, target, "0" * 64, 3)
        assert mismatch == ProviderResult(ProviderState.AMBIGUOUS)
        ambiguous = (uuid4(), target, digest, 1)
        assert (
            await FakeProvider(url, FakeMode.UNKNOWN).execute(*ambiguous)
        ).state == ProviderState.UNKNOWN
        assert (await provider.reconcile(*ambiguous)).state == ProviderState.UNKNOWN

    asyncio.run(exercise())
    with connect(action_database.admin) as db:
        assert db.execute("SELECT count(*) FROM fake_provider.no_effect").fetchone() == (2,)
        assert db.execute(
            "SELECT action_id,receipt_digest FROM fake_provider.effects"
        ).fetchall() == [(action_id, expected)]
    record_property("durable_no_effect_proofs", 2)
    record_property("commit_then_timeout_logical_effects", 1)
    record_property("transferred_absence_proofs", 0)


@pytest.mark.unit
def test_malformed_marker_is_ambiguous_without_connecting(monkeypatch):
    from integrations.fake_provider.credentials import FixtureCredential

    def connect(self):
        pytest.fail("a malformed marker must not open a provider connection")

    monkeypatch.setattr(FixtureCredential, "connect", connect)
    url = URL.create(
        "postgresql",
        username="buddy_fake_provider",
        password=secrets.token_hex(32),
        host="127.0.0.1",
        database="buddy_dev",
    )
    provider = FakeProvider(url)
    good = (uuid4(), "fixture:target", "a" * 64, 1)
    for bad in (
        ("not-a-uuid", *good[1:]),
        (good[0], "../escape", *good[2:]),
        (good[0], good[1], "A" * 64, 1),
        (*good[:3], 0),
        (*good[:3], True),
        (good[0], None, good[2], 1),
    ):
        for call in (provider.execute, provider.reconcile):
            assert asyncio.run(call(*bad)).state is ProviderState.AMBIGUOUS
