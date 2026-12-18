"""Actual owned PostgreSQL and TLS object-store outages, not API stubs."""

import asyncio
import os
import secrets
import socket
import time
from contextlib import ExitStack
from uuid import uuid4

import httpx2
import psycopg
import pytest
from conftest import POSTGRES_IMAGE, connect, create_workflow_goal, run, workflow_auth
from p07.minio_fixture import private_bucket
from p08_support import publication
from p09_support import rows
from p13.test_pilot_e2e import _http
from pydantic import SecretBytes, SecretStr

from buddy.gateway.app import create_app
from buddy.secrets import FixtureKeyRing, fixture_key_ref
from common.database import DatabaseSettings
from common.runtime_fixture import PATCH_BYTES
from integrations.object_store.minio import EncryptedMinio

pytestmark = [pytest.mark.gate("P13-T03"), pytest.mark.integration, pytest.mark.chaos]


@pytest.fixture(scope="session")
def restartable_postgres(docker):
    name = f"buddy-p13-fault-{uuid4().hex[:12]}"
    password = secrets.token_hex(32)
    # A restarted Docker container is allowed to allocate a different dynamic
    # port; reserve a random loopback port and pin it for this owned test stack.
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        fixed_port = reserved.getsockname()[1]
    run(
        [
            "docker",
            "run",
            "--detach",
            "--name",
            name,
            "--pull=never",
            "--publish",
            f"127.0.0.1:{fixed_port}:5432",
            "--env",
            "POSTGRES_PASSWORD",
            POSTGRES_IMAGE,
        ],
        env={**os.environ, "POSTGRES_PASSWORD": password},
    )
    try:
        host, port = run(["docker", "port", name, "5432/tcp"]).rsplit(":", 1)
        settings = DatabaseSettings(
            host=host,
            port=int(port),
            name="postgres",
            user="postgres",
            password=SecretStr(password),
        )
        _await_postgres(settings)
        yield name, settings
    finally:
        run(["docker", "rm", "--force", "--volumes", name])


@pytest.fixture(scope="session")
def postgres(restartable_postgres):
    # Module-local override only; no shared or demo database is restarted.
    return restartable_postgres[1]


def _await_postgres(settings):
    deadline = time.monotonic() + 30
    while True:
        try:
            with connect(settings):
                return
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                pytest.fail("owned fixture PostgreSQL did not start")
            time.sleep(0.1)


def test_owned_postgres_outage_is_bounded_and_reopens_same_authoritative_goal(
    github_database, restartable_postgres, record_property
):
    db = github_database
    container, admin = restartable_postgres
    goal = create_workflow_goal(db)

    async def scenario():
        async with (
            _http(create_app(db.settings, db.gateway)) as port,
            httpx2.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", timeout=6, trust_env=False
            ) as owner,
        ):
            path = f"/api/v1/goals/{goal}"
            options = {"params": {"project_id": str(db.project_a)}, "headers": workflow_auth(db)}
            before = await owner.get(path, **options)
            assert before.status_code == 200 and before.json()["status"] == "COMMITTED"
            await asyncio.to_thread(run, ["docker", "stop", "--time", "1", container])
            try:
                start = time.monotonic()
                down = await owner.get(path, **options)
                elapsed = time.monotonic() - start
                assert down.status_code == 503 and down.json()["code"] == "DEPENDENCY_UNAVAILABLE"
                assert "password" not in down.text and "COMMITTED" not in down.text
            finally:
                await asyncio.to_thread(run, ["docker", "start", container])
                await asyncio.to_thread(_await_postgres, admin)
            again = await owner.get(path, **options)
            assert again.status_code == 200 and again.json() == before.json()
            assert rows(
                db, "SELECT count(*) FROM workflow_bridge.deliveries WHERE goal_id=%s", goal
            ) == [(1,)]
            assert rows(db, "SELECT count(*) FROM executor.action_attempts") == [(0,)]
            return elapsed

    elapsed = asyncio.run(scenario())
    record_property("owned_postgres_process_stopped_and_restarted", True)
    record_property("unavailable_http_status", 503)
    record_property("unavailable_response_ms", round(1000 * elapsed))
    record_property("duplicate_commands_or_effects", 0)


def test_private_tls_blob_process_unavailable_never_returns_unverified_bytes(
    github_database, record_property
):
    db = github_database

    async def scenario():
        with ExitStack() as owned:
            bucket = owned.enter_context(private_bucket())
            key = SecretBytes(secrets.token_bytes(32))
            ref = fixture_key_ref(1, key)
            storage = EncryptedMinio(bucket, FixtureKeyRing(ref, {ref: key}))
            async with (
                publication(db, storage) as p,
                _http(
                    create_app(db.settings, db.gateway, artifact_store=storage.read_only())
                ) as port,
                httpx2.AsyncClient(
                    base_url=f"http://127.0.0.1:{port}", timeout=6, trust_env=False
                ) as owner,
            ):
                goal = await p.create()
                options = {
                    "params": {"project_id": str(db.project_a)},
                    "headers": workflow_auth(db),
                }
                refs = await owner.get(f"/api/v1/goals/{goal}/artifacts", **options)
                assert refs.status_code == 200
                diff = None
                for artifact in refs.json():
                    path = f"/api/v1/artifacts/{artifact}/download"
                    good = await owner.get(path, **options)
                    if good.content == PATCH_BYTES:
                        diff = path
                        break
                assert diff is not None
                # Stop only the real local TLS MinIO process this test started.
                owned.close()
                missing = await owner.get(diff, **options)
                assert missing.status_code == 503
                assert missing.json()["code"] == "ARTIFACT_UNAVAILABLE"
                assert b"calc.py" not in missing.content
                assert rows(db, "SELECT count(*) FROM fake_provider.github_effects") == [(0,)]
                assert rows(db, "SELECT count(*) FROM policy.approvals") == [(0,)]

    asyncio.run(scenario())
    record_property("actual_tls_minio_process_unavailable", True)
    record_property("plaintext_or_protected_effects_during_outage", 0)
