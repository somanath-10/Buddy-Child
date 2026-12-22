import json
import os
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import httpx2
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from conftest import ROOT, connect, run
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from psycopg import sql
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, text

from buddy.gateway.app import create_app
from buddy.gateway.settings import Settings
from buddy.module_events.ports import (
    CommandKind,
    DirectPort,
    DurableCommand,
    DurableCommandStore,
    ProgressHint,
    VolatileEventBus,
)
from buddy.module_events.postgres import CommandConflict, PostgresCommandStore
from buddy.module_events.progress import BoundedProgressBus
from common.database import DatabaseSettings


@pytest.mark.gate("P00-T06")
@pytest.mark.integration
@pytest.mark.security
def test_container_build_context_excludes_local_metadata_and_credentials(docker, tmp_path):
    context = tmp_path / "context"
    context.mkdir()
    shutil.copyfile(ROOT / ".dockerignore", context / ".dockerignore")
    (context / "Dockerfile").write_text(
        "FROM scratch\nCOPY src /src\nCOPY migrations /migrations\n"
    )
    inputs = {
        "src/buddy/example.py",
        "migrations/buddy/versions/example.py",
        "migrations/child_ai/example.sql",
    }
    excluded = {
        "src/.DS_Store",
        "src/buddy/._example.py",
        "src/buddy/.env.local",
        "src/buddy/developer.env",
        "src/buddy/__pycache__/example.pyc",
        "src/buddy/.secrets/value",
        "src/buddy/tokens/value",
        "migrations/buddy/versions/local.key",
        "migrations/child_ai/local.pem",
        "migrations/child_ai/private.token",
    }
    for name in inputs | excluded:
        path = context / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic fixture marker\n")

    tag = f"buddy-context-test-{uuid4().hex}:temporary"
    container = None
    try:
        run(["docker", "build", "--network", "none", "--tag", tag, str(context)])
        container = run(["docker", "create", "--entrypoint", "/unused", tag])
        archive = tmp_path / "filesystem.tar"
        run(["docker", "export", "--output", str(archive), container])
        with tarfile.open(archive) as exported:
            copied = {entry.name for entry in exported if entry.isfile()}
        assert inputs <= copied
        assert not excluded & copied
    finally:
        if container:
            run(["docker", "rm", container])
        subprocess.run(["docker", "image", "rm", tag], capture_output=True, timeout=20, check=False)


@pytest.mark.gate("P00-T01")
@pytest.mark.unit
@pytest.mark.parametrize("filename", [".env", "local.env"])
def test_signal_desk_private_credentials(tmp_path, monkeypatch, filename):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    helpers = runpy.run_path(str(ROOT / "scripts" / "signal_desk_local.py"))
    create = helpers["create"]
    resolve = helpers["credentials_path"]
    env = tmp_path / filename
    if filename == "local.env":
        create(env)
    assert resolve(tmp_path) == env
    create(env)
    before = sha256(env.read_bytes()).hexdigest()
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert len(env.read_bytes().splitlines()) == len(helpers["LOCAL_KEYS"]) == 25
    create(env)
    assert sha256(env.read_bytes()).hexdigest() == before
    env.chmod(0o644)
    with pytest.raises(PermissionError, match="owner-only"):
        resolve(tmp_path)
    env.chmod(0o600)
    assert not (tmp_path / ("local.env" if filename == ".env" else ".env")).exists()

    extra = tmp_path / "other"
    extra.mkdir()
    os.symlink(env, extra / ".env")
    with pytest.raises(ValueError, match="symbolic links"):
        resolve(extra)
    (extra / ".env").unlink()
    create(extra / ".env")
    create(extra / "local.env")
    with pytest.raises(ValueError, match="both"):
        resolve(extra)


@pytest.mark.gate("P00-T01")
@pytest.mark.integration
@pytest.mark.e2e
def test_p00_t01_clean_compose(stack, record_property):
    args, url = stack
    services = json.loads(run([*args, "config", "--format", "json"]))["services"]
    assert not services["db"].get("ports")
    assert not services["api"].get("ports")
    assert services["edge"]["ports"][0]["host_ip"] == "127.0.0.1"
    assert "BUDDY_LOCAL_GATEWAY_PASSWORD" not in services["api"]["environment"]
    assert services["api"]["environment"]["BUDDY_DB_USER"] == "buddy_gateway"
    for route in ("live", "ready"):
        response = httpx2.get(f"{url}/health/{route}", timeout=4, trust_env=False)
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        request_id = response.headers["x-request-id"]
        assert UUID(request_id).version == 4
        assert response.headers["x-correlation-id"] == request_id
        record_property(f"{route}_status", response.status_code)
    revision = run(
        [
            *args,
            "exec",
            "-T",
            "db",
            "psql",
            "-U",
            "buddy_bootstrap",
            "-d",
            "buddy_dev",
            "-Atqc",
            "SELECT version_num FROM alembic_version",
        ]
    )
    config = Config(str(ROOT / "alembic.ini"))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None and revision == head
    record_property("migration", revision)
    record_property("database_published_ports", 0)


@pytest.mark.gate("P00-T02")
@pytest.mark.unit
@pytest.mark.contract
def test_p00_t02_health_surface_and_lock(record_property):
    app = create_app(Settings(env="test"))
    paths = app.openapi()["paths"]
    assert set(paths) == {"/health/live", "/health/ready"}
    assert "503" in paths["/health/ready"]["get"]["responses"]
    with TestClient(app) as client:
        assert client.get("/health/live").json() == {"status": "ok"}
        for url in ("/", "/docs", "/openapi.json", "/api/v1/goals"):
            response = client.get(url)
            assert response.status_code == 404
            assert response.json() == {
                "code": "NOT_FOUND",
                "message": "Resource not found.",
                "request_id": response.headers["x-request-id"],
                "retryable": False,
            }
        assert client.post("/health/live").status_code == 405
    run(["uv", "lock", "--check"])
    record_property("public_health_routes", 2)
    record_property("uv_lock_check_exit", 0)


@pytest.mark.gate("P00-T03")
@pytest.mark.unit
@pytest.mark.security
@pytest.mark.parametrize(
    "flag,value",
    [
        ("FAKE_ADAPTERS", "false"),
        ("PROTECTED_WRITES", "true"),
        ("LEARNER_L0", "true"),
        ("RESEARCHER", "true"),
        ("COMMS", "true"),
        ("OPTIONAL_INTEGRATIONS", "true"),
        ("ENV", "pilot"),
        ("ENV", "production"),
    ],
)
def test_p00_t03_insecure_settings_rejected(monkeypatch, flag, value):
    monkeypatch.setenv(f"BUDDY_{flag}", value)
    with pytest.raises(ValidationError):
        create_app()


@pytest.mark.gate("P00-T03")
@pytest.mark.unit
@pytest.mark.security
def test_p00_t03_gateway_dedicated_identity():
    with pytest.raises(ValueError, match="dedicated PostgreSQL identity"):
        create_app(database=DatabaseSettings(user="buddy_bootstrap"))


@pytest.mark.gate("P00-T04")
@pytest.mark.integration
@pytest.mark.chaos
def test_p00_t04_database_stop_and_recovery(stack, record_property):
    args, url = stack
    run([*args, "stop", "-t", "2", "db"])
    try:
        with httpx2.Client(base_url=url, timeout=4, trust_env=False) as client:
            assert client.get("/health/live").status_code == 200
            started = time.monotonic()
            response = client.get("/health/ready")
            elapsed = time.monotonic() - started
            assert response.status_code == 503
            assert response.json() == {
                "code": "DEPENDENCY_UNAVAILABLE",
                "message": "A required dependency is unavailable.",
                "request_id": response.headers["x-request-id"],
                "retryable": True,
            }
            record_property("outage_live", 200)
            record_property("outage_ready", 503)
            record_property("outage_ready_elapsed_ms", round(elapsed * 1000))
    finally:
        run([*args, "up", "-d", "--wait", "db"])
    with httpx2.Client(base_url=url, timeout=4, trust_env=False) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 200
    record_property("recovered_ready", 200)


@pytest.mark.gate("P00-T05")
@pytest.mark.integration
def test_p00_t05_empty_migration_and_rerun(baseline, record_property):
    config = Config(str(ROOT / "alembic.ini"))
    with connect(baseline) as db:
        assert db.execute("SELECT to_regclass('public.alembic_version')").fetchone() == (None,)
    command.upgrade(config, "0001_foundation")
    with connect(baseline) as db:
        before = db.execute("""
            SELECT version_num, 'workflow_bridge.command_outbox'::regclass::oid
            FROM alembic_version
            """).fetchone()
        assert before is not None and before[0] == "0001_foundation"
        assert db.execute("SELECT count(*) FROM workflow_bridge.command_outbox").fetchone() == (0,)
    command.upgrade(config, "0001_foundation")
    with connect(baseline) as db:
        after = db.execute("""
            SELECT version_num, 'workflow_bridge.command_outbox'::regclass::oid
            FROM alembic_version
            """).fetchone()
    assert after == before
    record_property("prior_version_table_exists", False)
    record_property("empty_outbox_rows", 0)
    record_property("rerun_same_relation", True)
    record_property("revision", before[0])


@pytest.mark.gate("P00-T06")
@pytest.mark.security
@pytest.mark.unit
def test_p00_t06_redaction_and_secret_scan(caplog, record_property):
    synthetic_value = "synthetic-private-input-canary"
    assert synthetic_value not in repr(DatabaseSettings(password=SecretStr(synthetic_value)))
    app = create_app(Settings(env="test"))

    # A trusted test-only route injects an internal error with sensitive context.
    @app.get("/fixture-error", include_in_schema=False)
    async def failing_health_fixture():
        raise RuntimeError(synthetic_value)

    with TestClient(app) as client:
        response = client.get(
            f"/fixture-error?raw={synthetic_value}",
            headers={"X-Request-ID": synthetic_value, "X-Correlation-ID": synthetic_value},
        )
    assert response.status_code == 500
    assert response.json()["code"] == "INTERNAL_ERROR"
    assert synthetic_value not in (response.text + str(response.headers) + caplog.text)
    assert json.loads(caplog.records[-1].message) == {
        "event": "request_error",
        "request_id": response.headers["x-request-id"],
        # Only the class, SQLSTATE and registered route template; never the message or query.
        "error": "RuntimeError",
        "sqlstate": None,
        "route": "/fixture-error",
    }
    if shutil.which("gitleaks") is None or shutil.which("actionlint") is None:
        pytest.skip("pinned gitleaks and actionlint are required")
    run(["gitleaks", "dir", ".", "--redact", "--no-banner", "--config", ".gitleaks.toml"])
    workflow = ROOT / ".github/workflows/ci.yml"
    assert "${{ secrets." not in workflow.read_text()
    run(["actionlint", str(workflow)])
    record_property("secret_scan_exit", 0)
    record_property("workflow_lint_exit", 0)
    record_property("canary_in_response_or_logs", False)


@pytest.mark.gate("P00-T07")
@pytest.mark.integration
@pytest.mark.security
def test_p00_t07_actual_role_grants(upgraded, record_property):
    blocked_roles = ("buddy_executor", "buddy_runtime", "buddy_sandbox", "buddy_learner")
    with connect(upgraded) as db:
        for role in blocked_roles:
            assert db.execute(
                """
                SELECT rolcanlogin, has_database_privilege(rolname, current_database(), 'CONNECT'),
                    has_schema_privilege(rolname, 'workflow_bridge', 'USAGE'),
                    has_table_privilege(rolname, 'workflow_bridge.command_outbox', 'INSERT')
                FROM pg_roles WHERE rolname = %s
                """,
                (role,),
            ).fetchone() == (False, False, False, False)
            with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
                db.execute("SELECT * FROM workflow_bridge.command_outbox")
        assert db.execute("""
            SELECT tableowner FROM pg_tables
            WHERE schemaname = 'workflow_bridge' AND tablename = 'command_outbox'
            """).fetchone() == ("buddy_workflow_bridge_owner",)
        for permission in ("UPDATE", "DELETE", "TRUNCATE"):
            assert db.execute(
                """
                SELECT has_table_privilege('buddy_workflow_bridge', 'workflow_bridge.command_outbox', %s)
                """,
                (permission,),
            ).fetchone() == (False,)
        password = uuid4().hex
        db.execute(sql.SQL("ALTER ROLE buddy_gateway PASSWORD {}").format(sql.Literal(password)))
    config = upgraded.model_copy(update={"user": "buddy_gateway", "password": SecretStr(password)})
    with connect(config, autocommit=True) as gateway:
        assert gateway.execute("SELECT 1").fetchone() == (1,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            gateway.execute("SELECT * FROM workflow_bridge.command_outbox")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            gateway.execute("CREATE TABLE public.fixture (id int)")
    record_property("roles_denied", len(blocked_roles))
    record_property("gateway_reads_outbox", False)
    record_property("table_owner", "buddy_workflow_bridge_owner")


class FixtureDirectPort:
    """Synthetic owner used only to exercise both typed direct call paths."""

    def __init__(self):
        self.version = 0

    def query(self, request: UUID, *, deadline: datetime) -> int:
        assert datetime.now(UTC) < deadline
        return self.version

    def execute(self, command: UUID, *, deadline: datetime) -> int:
        assert datetime.now(UTC) < deadline
        self.version += 1
        return self.version


@pytest.mark.gate("P04-T10")
@pytest.mark.unit
def test_progress_bus_without_a_reader_keeps_the_newest_hints():
    bus = BoundedProgressBus()
    goal_id = uuid4()
    accepted = [
        bus.publish(
            ProgressHint(goal_id=goal_id, observed_version=v, occurred_at=datetime.now(UTC))
        )
        for v in range(1, 71)
    ]
    assert accepted.count(False) == bus.dropped == 6
    versions = []
    while (hint := bus.poll()) is not None:
        versions.append(hint.observed_version)
    assert versions == list(range(7, 71))


@pytest.mark.gate("P00-T08")
@pytest.mark.integration
@pytest.mark.contract
def test_p00_t08_ports_persist_only_durable_command(upgraded, record_property):
    fixture = FixtureDirectPort()
    owner: DirectPort[UUID, int, UUID, int] = fixture
    goal_id = uuid4()
    deadline = datetime(2099, 1, 1, tzinfo=UTC)
    assert owner.query(goal_id, deadline=deadline) == 0
    assert owner.execute(goal_id, deadline=deadline) == 1
    hints: VolatileEventBus = BoundedProgressBus(capacity=1)
    first = ProgressHint(goal_id=goal_id, observed_version=1, occurred_at=datetime.now(UTC))
    schema = json.loads((ROOT / "contracts/progress-hint.schema.json").read_text())
    Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER).validate(
        first.model_dump(mode="json")
    )
    newer = first.model_copy(update={"observed_version": 2})
    assert hints.publish(first)
    # A full buffer keeps the newest hint, so an undrained bus never blocks new progress.
    assert not hints.publish(newer)
    assert hints.poll() == newer
    assert hints.poll() is None
    assert owner.query(goal_id, deadline=deadline) == 1
    command = DurableCommand(id=uuid4(), kind=CommandKind.WORKFLOW_START, subject_ref=goal_id)
    engine = create_engine(upgraded.url())
    try:
        with engine.begin() as tx:
            tx.execute(text("SET LOCAL ROLE buddy_workflow_bridge"))
            store: DurableCommandStore = PostgresCommandStore(tx)
            assert store.get(command.id) is None
            assert store.append(command) == command
            assert store.append(command) == command
            with pytest.raises(CommandConflict):
                store.append(command.model_copy(update={"subject_ref": uuid4()}))
            with connect(upgraded) as db:
                assert db.execute(
                    "SELECT count(*) FROM workflow_bridge.command_outbox"
                ).fetchone() == (0,)
        with engine.begin() as tx:
            tx.execute(text("SET LOCAL ROLE buddy_workflow_bridge"))
            assert PostgresCommandStore(tx).get(command.id) == command
        with pytest.raises(RuntimeError, match="simulate rollback"), engine.begin() as tx:
            tx.execute(text("SET LOCAL ROLE buddy_workflow_bridge"))
            PostgresCommandStore(tx).append(command.model_copy(update={"id": uuid4()}))
            raise RuntimeError("simulate rollback")
        with connect(upgraded) as db:
            assert db.execute("SELECT count(*) FROM workflow_bridge.command_outbox").fetchone() == (
                1,
            )
    finally:
        engine.dispose()
    record_property("owner_version_after_hint_drop", owner.query(goal_id, deadline=deadline))
    record_property("before_commit_outbox_rows", 0)
    record_property("after_retry_and_rollback_outbox_rows", 1)


@pytest.mark.gate("P00-T08")
@pytest.mark.integration
def test_p00_t08_concurrent_duplicate_commands(upgraded, record_property):
    command = DurableCommand(id=uuid4(), kind=CommandKind.WORKFLOW_SIGNAL, subject_ref=uuid4())
    barrier = Barrier(4, timeout=5)
    engine = create_engine(upgraded.url())

    def submit() -> DurableCommand:
        with engine.begin() as tx:
            tx.execute(text("SET LOCAL ROLE buddy_workflow_bridge"))
            barrier.wait()
            return PostgresCommandStore(tx).append(command)

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            attempts = [pool.submit(submit) for _ in range(4)]
            assert [attempt.result(timeout=10) for attempt in attempts] == [command] * 4
        with connect(upgraded) as db:
            assert db.execute("SELECT id FROM workflow_bridge.command_outbox").fetchall() == [
                (command.id,)
            ]
    finally:
        engine.dispose()
    record_property("concurrent_attempts", 4)
    record_property("persisted_command_rows", 1)


@pytest.mark.gate("P00-T09")
@pytest.mark.unit
@pytest.mark.contract
def test_p00_t09_gate_runner(tmp_path: Path, record_property):
    output = tmp_path / "evidence"
    fixture = tmp_path / "test_synthetic.py"
    fixture.write_text(
        "import pytest\n"
        "@pytest.mark.gate('P00-T02')\n"
        "def test_one(): pass\n"
        "@pytest.mark.gate('P00-T03')\n"
        "@pytest.mark.skip(reason='fixture dependency blocked')\n"
        "def test_skip(): pass\n"
    )

    def invoke(mode, value):
        return subprocess.run(
            [
                sys.executable,
                "scripts/run_gates.py",
                mode,
                value,
                "--tests",
                str(fixture),
                "--output-dir",
                str(output),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def status(gate_id):
        return json.loads((output / f"{gate_id}.json").read_text())["status"]

    assert invoke("gate", "P00-T99").returncode == 2
    assert invoke("gate", "P00-T02").returncode == 0
    assert status("P00-T02") == "PASS"
    assert invoke("gate", "P00-T01").returncode != 0
    assert status("P00-T01") == "NOT RUN"
    assert invoke("phase", "P00").returncode != 0
    assert status("P00-T03") == "BLOCKED"
    assert invoke("regression", "P00").returncode != 0
    assert len(list(output.glob("P00-T*.json"))) == 9
    record_property("unknown_exit", 2)
    record_property("empty_status", status("P00-T01"))
    record_property("skipped_status", status("P00-T03"))
    record_property("regression_evidence_rows", 9)


@pytest.mark.gate("P13-T06")
@pytest.mark.integration
@pytest.mark.e2e
def test_p13_t06_fresh_pinned_images_and_nondestructive_recreate(stack, record_property):
    import asyncio
    import hashlib
    import os

    from fixture_launcher import DockerSandbox

    args, origin = stack
    project = args[-1]
    assert project.startswith("buddy-p00-test-")
    learner = project + "-learner:latest"
    # The already-fresh P00 Compose stack supplies the other two images and live database.
    frozen = os.getenv("BUDDY_P13_CANDIDATE_JSON")
    candidate = json.loads(Path(frozen).read_bytes())["runtime"] if frozen else None
    if not candidate:
        run([*args, "--profile", "learning", "build", "child-migrate"])
    artifacts = {}

    def running_image(service):
        container_id = run([*args, "ps", "-q", service])
        assert container_id
        return run(["docker", "inspect", "--format", "{{.Image}}", container_id])

    try:
        for family in ("foundation", "learner", "edge", "sandbox"):
            if family == "sandbox":
                identifier = "sha256:" + asyncio.run(DockerSandbox.build()).image_digest
            elif family == "learner":
                identifier = run(["docker", "image", "inspect", "--format", "{{.Id}}", learner])
            else:
                identifier = running_image("api" if family == "foundation" else "edge")
            report = json.loads(
                run(
                    [
                        sys.executable,
                        "scripts/build_inventory.py",
                        family,
                        identifier,
                    ]
                )
            )
            props = report["metadata"]["properties"]
            descriptor = next(
                p["value"] for p in props if p["name"] == "buddy:oci-descriptor-digest"
            )
            assert descriptor.startswith("sha256:") and len(descriptor) == 71
            assert len(report["components"]) >= 4
            assert any(p["name"] == "buddy:pinned-base" for p in props)
            data = json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n"
            output = os.getenv("BUDDY_P13_SBOM_DIR")
            if output and candidate is None:
                target = Path(output)
                assert target.is_dir()
                with (target / f"{family}.cdx.json").open("xb") as evidence:
                    evidence.write(data.encode())
            artifacts[family] = {
                "local_id": identifier,
                "descriptor_digest": descriptor,
                "sbom_sha256": hashlib.sha256(data.encode()).hexdigest(),
                "components": len(report["components"]),
            }
            if candidate is not None:
                assert output is not None
                assert artifacts[family] == candidate[family], f"{family}: prepared image changed"
                assert (Path(output) / f"{family}.cdx.json").read_bytes() == data.encode()
        secret = run(
            [*args, "exec", "-T", "api", "python", "-m", "buddy.dev_fixture", "token", "owner-a"]
        )
        with httpx2.Client(
            base_url=origin,
            trust_env=False,
            timeout=8,
            headers={
                "Authorization": "Bearer " + secret,
            },
        ) as client:
            projects = client.get("/api/v1/projects")
            assert projects.status_code == 200
            project_id = projects.json()["items"][0]["id"]
            draft = client.post(
                "/api/v1/intent-drafts",
                json={
                    "project_id": project_id,
                    "owner_words": "Review my demo repo, do not deploy.",
                },
            )
            assert draft.status_code == 201
            committed = client.post(
                "/api/v1/goals",
                headers={"Idempotency-Key": str(uuid4())},
                json={
                    "project_id": project_id,
                    "draft_id": draft.json()["id"],
                    "expected_version": draft.json()["version"],
                },
            )
            assert committed.status_code == 202
            goal = "/api/v1/goals/" + committed.json()["goal_id"]
            before = client.get(goal, params={"project_id": project_id})
            assert before.status_code == 200
        # No migration, database restart/deletion, or effect dispatch in this restart.
        run(
            [
                *args,
                "up",
                "-d",
                "--no-deps",
                "--no-build",
                "--pull",
                "never",
                "--force-recreate",
                "--wait",
                "--wait-timeout",
                "45",
                "api",
                "edge",
            ]
        )
        assert running_image("api") == artifacts["foundation"]["local_id"]
        assert running_image("edge") == artifacts["edge"]["local_id"]
        after = httpx2.get(
            origin + goal,
            params={"project_id": project_id},
            trust_env=False,
            timeout=8,
            headers={"Authorization": "Bearer " + secret},
        )
        assert after.status_code == 200 and after.json() == before.json()
        record_property("actual_local_runtime_images", artifacts)
        record_property("recreated_pinned_gateway_preserved_goal", True)
        record_property("database_downgraded", False)
    finally:
        # Remove only this suite's image alias, never caller/user images or volumes.
        subprocess.run(
            ["docker", "image", "rm", learner], capture_output=True, timeout=20, check=False
        )


@pytest.mark.gate("P00-T01")
@pytest.mark.unit
def test_local_migrate_names_missing_credentials_and_finds_config(monkeypatch, tmp_path):
    from buddy import local_migrate

    for name in local_migrate.REQUIRED.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BUDDY_LOCAL_WORKER_PASSWORD", "x" * 32)
    with pytest.raises(RuntimeError, match="BUDDY_LOCAL_GATEWAY_PASSWORD") as missing:
        local_migrate.main()
    assert "BUDDY_LOCAL_WORKER_PASSWORD" not in str(missing.value)
    # The config no longer depends on the working directory.
    monkeypatch.delenv("BUDDY_ALEMBIC_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    assert local_migrate.alembic_config() == (ROOT / "alembic.ini").resolve()
    monkeypatch.setenv("BUDDY_ALEMBIC_CONFIG", str(tmp_path / "absent.ini"))
    with pytest.raises(RuntimeError, match="BUDDY_ALEMBIC_CONFIG"):
        local_migrate.alembic_config()
