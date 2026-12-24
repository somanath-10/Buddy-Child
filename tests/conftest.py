import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr

from buddy.gateway.settings import Settings
from buddy.identity.fixtures import seed_fixture_owners
from buddy.identity.tokens import issue_fixture_token
from common.database import DatabaseSettings

ROOT = Path(__file__).resolve().parents[1]


def support_image(family: str) -> str:
    """The prepared release image, or a local tag named after the exact files it is built from."""
    frozen = os.environ.get("BUDDY_P13_CANDIDATE_JSON")
    if frozen:
        return str(json.loads(Path(frozen).read_bytes())["supporting"][family]["local_id"])
    digest = hashlib.sha256()
    for path in sorted((ROOT / "infrastructure" / family).iterdir()):
        digest.update(path.name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return f"buddy-fixture-{family}:{digest.hexdigest()[:16]}"


# Always run with --pull=never: these names exist only on this machine.
POSTGRES_IMAGE = support_image("database")
TEMPORAL_IMAGE = support_image("temporal")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--require-no-skips", action="store_true", default=False)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    reports = session.config.pluginmanager.get_plugin("terminalreporter")
    if (
        session.config.getoption("--require-no-skips")
        and exitstatus == 0
        and any(reports.stats.get(status) for status in ("skipped", "xfailed", "xpassed"))
    ):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(scope="session")
def docker() -> None:
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI required")
    result = subprocess.run(["docker", "info"], capture_output=True, timeout=15)
    if result.returncode:
        pytest.skip("Docker engine unavailable")
    for family, image in (("database", POSTGRES_IMAGE), ("temporal", TEMPORAL_IMAGE)):
        if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode:
            assert not image.startswith("sha256:"), f"prepared {family} image is missing"
            run(["docker", "build", "--quiet", "--tag", image, f"infrastructure/{family}"])


def run(args: list[str], *, env: dict[str, str] | None = None, cwd: Path = ROOT) -> str:
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=360)
    if result.returncode:
        # Keep output containing commands or subprocess environment out of pytest evidence.
        pytest.fail(f"{args[0]} command exited {result.returncode}")
    return result.stdout.strip()


@pytest.fixture(scope="module")
def stack(
    docker: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[list[str], str]]:
    compose = shlex.split(os.getenv("COMPOSE", "docker compose"))
    if not compose or shutil.which(compose[0]) is None:
        pytest.skip("Docker Compose required")
    if subprocess.run([*compose, "version"], capture_output=True, timeout=10).returncode:
        pytest.skip("Docker Compose required")
    directory = tmp_path_factory.mktemp("compose")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env_file = directory / "local.env"
    run([sys.executable, "scripts/local_env.py", str(env_file)])
    with env_file.open("a") as file:
        file.write(f"BUDDY_API_PORT={port}\n")
    project = f"buddy-p00-test-{uuid4().hex[:10]}"
    args = [
        "env",
        "-u",
        "BUDDY_API_PORT",
        "-u",
        "COMPOSE_PROJECT_NAME",
        "-u",
        "BUDDY_LOCAL_POSTGRES_PASSWORD",
        "-u",
        "BUDDY_LOCAL_GATEWAY_PASSWORD",
        "-u",
        "BUDDY_FIXTURE_AUTH_KEY",
        "-u",
        "BUDDY_FIXTURE_INGRESS_KEY",
        "-u",
        "BUDDY_LOCAL_WORKER_PASSWORD",
        "-u",
        "BUDDY_LOCAL_RELAY_PASSWORD",
        "-u",
        "BUDDY_LOCAL_EXECUTOR_PASSWORD",
        "-u",
        "BUDDY_LOCAL_FAKE_PROVIDER_PASSWORD",
        "-u",
        "BUDDY_LOCAL_FAKE_READER_PASSWORD",
        "-u",
        "BUDDY_LOCAL_LEARNING_FEED_PASSWORD",
        "-u",
        "BUDDY_LOCAL_CHILD_POSTGRES_PASSWORD",
        "-u",
        "BUDDY_LOCAL_CHILD_INGEST_PASSWORD",
        "-u",
        "BUDDY_LEARNING_TOKEN",
        "-u",
        "BUDDY_LEARNING_SIGNING_KEY",
        "-u",
        "BUDDY_LOCAL_SHADOW_OBSERVER_PASSWORD",
        "-u",
        "BUDDY_LOCAL_SHADOW_SUBMITTER_PASSWORD",
        "-u",
        "BUDDY_LOCAL_CHILD_SNAPSHOT_PASSWORD",
        "-u",
        "BUDDY_LOCAL_CHILD_ADVICE_PASSWORD",
        "-u",
        "BUDDY_LOCAL_ADVICE_TOKEN",
        "-u",
        "BUDDY_LOCAL_ADVICE_SIGNING_KEY",
        "BUDDY_SHADOW_OBSERVER=false",
        "BUDDY_P05_FIXTURES=false",
        "BUDDY_DEV_FIXTURES=true",
        *compose,
        "-f",
        "infrastructure/compose/compose.yml",
        "--env-file",
        str(env_file),
        "-p",
        project,
    ]
    frozen = os.environ.get("BUDDY_P13_CANDIDATE_JSON")
    prepared = json.loads(Path(frozen).read_bytes()) if frozen else None
    images = {**prepared["runtime"], **prepared["supporting"]} if prepared else None
    tagged = []
    try:
        if images:
            for family in ("foundation", "edge", "learner", "database", "temporal"):
                identifier = images[family]["local_id"]
                assert re.fullmatch(r"sha256:[0-9a-f]{64}", identifier)
                tag = f"{project}-{family}:latest"
                run(["docker", "image", "tag", identifier, tag])
                tagged.append(tag)
        start = ["--no-build", "--pull", "never"] if images else ["--build"]
        run([*args, "up", *start, "--wait", "--wait-timeout", "100"])
        yield args, f"http://127.0.0.1:{port}"
    finally:
        # Only the fixture's randomly named volumes and image are disposable.
        run([*args, "down", "--volumes", "--rmi", "local"])
        # Compose may retain explicitly tagged fixture images. Remove only this run's tags.
        subprocess.run(
            [
                "docker",
                "image",
                "rm",
                *(
                    tagged
                    or [
                        f"{project}-{family}:latest"
                        for family in ("foundation", "edge", "database", "temporal")
                    ]
                ),
            ],
            capture_output=True,
            timeout=20,
            check=False,
        )


@pytest.fixture(scope="session")
def postgres(docker: None) -> Iterator[DatabaseSettings]:
    name = f"buddy-p00-pg-{uuid4().hex[:10]}"
    password = secrets.token_hex(32)
    run(
        [
            "docker",
            "run",
            "--detach",
            "--name",
            name,
            "--publish",
            "127.0.0.1::5432",
            "--pull=never",
            "--env",
            "POSTGRES_PASSWORD",
            POSTGRES_IMAGE,
        ],
        env={**os.environ, "POSTGRES_PASSWORD": password},
    )
    try:
        published = run(["docker", "port", name, "5432/tcp"])
        host, port = published.rsplit(":", maxsplit=1)
        config = DatabaseSettings(
            host=host,
            port=int(port),
            name="postgres",
            user="postgres",
            password=SecretStr(password),
        )
        deadline = time.monotonic() + 40
        while True:
            try:
                with connect(config):
                    break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    pytest.fail("disposable PostgreSQL did not accept a TCP connection")
                time.sleep(0.15)
        yield config
    finally:
        run(["docker", "rm", "--force", "--volumes", name])


def connect(config: DatabaseSettings, *, autocommit: bool = False) -> psycopg.Connection:
    return psycopg.connect(
        host=config.host,
        port=config.port,
        dbname=config.name,
        user=config.user,
        password=config.password.get_secret_value() if config.password else None,
        connect_timeout=2,
        autocommit=autocommit,
    )


@pytest.fixture
def baseline(
    postgres: DatabaseSettings, monkeypatch: pytest.MonkeyPatch
) -> Iterator[DatabaseSettings]:
    name = f"buddy_test_{uuid4().hex[:12]}"
    with connect(postgres, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    settings = postgres.model_copy(update={"name": name})
    assert settings.password
    for key, value in {
        "HOST": settings.host,
        "PORT": str(settings.port),
        "NAME": name,
        "USER": settings.user,
        "PASSWORD": settings.password.get_secret_value(),
    }.items():
        monkeypatch.setenv(f"BUDDY_DB_{key}", value)
    try:
        yield settings
    finally:
        with connect(postgres, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def upgraded(baseline: DatabaseSettings) -> DatabaseSettings:
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0001_foundation")
    return baseline


@pytest.fixture(scope="session")
def temporal_address(docker: None) -> Iterator[str]:
    name = f"buddy-test-temporal-{uuid4().hex[:12]}"
    run(
        [
            "docker",
            "run",
            "--detach",
            "--name",
            name,
            "--publish",
            "127.0.0.1::7233",
            "--pull=never",
            TEMPORAL_IMAGE,
            "server",
            "start-dev",
            "--ip",
            "0.0.0.0",
            "--headless",
            "--db-filename",
            "/tmp/buddy-test-workflows.sqlite",
            "--dynamic-config-value",
            "system.workflowTimeSkippingEnabled=true",
        ]
    )
    try:
        address = run(["docker", "port", name, "7233/tcp"])
        deadline = time.monotonic() + 40
        while True:
            health = subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "temporal",
                    "operator",
                    "cluster",
                    "health",
                    "--address",
                    "127.0.0.1:7233",
                ],
                capture_output=True,
                timeout=8,
            )
            if health.returncode == 0 and b"SERVING" in health.stdout:
                break
            if time.monotonic() >= deadline:
                pytest.fail("real disposable Temporal never reported SERVING")
            time.sleep(0.2)
        yield address
    finally:
        run(["docker", "rm", "--force", "--volumes", name])


@dataclass(frozen=True)
class WorkflowTestDatabase:
    admin: DatabaseSettings
    gateway: DatabaseSettings
    worker: DatabaseSettings
    relay: DatabaseSettings
    project_a: UUID
    project_b: UUID
    settings: Settings


@pytest.fixture
def workflow_database(upgraded: DatabaseSettings) -> WorkflowTestDatabase:
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0005_temporal_workflow")
    credentials = {}
    with connect(upgraded) as admin:
        seed_fixture_owners(admin)
        projects = dict(admin.execute("SELECT scope_key,id FROM identity.projects").fetchall())
        for user in ("buddy_gateway", "buddy_workflow_worker", "buddy_workflow_relay"):
            password = secrets.token_hex(32)
            admin.execute(
                sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(user), sql.Literal(password)
                )
            )
            credentials[user] = upgraded.model_copy(
                update={"user": user, "password": SecretStr(password)}
            )
    settings = Settings(
        env="test",
        dev_fixtures=True,
        fixture_auth_key=SecretStr(secrets.token_hex(32)),
        fixture_ingress_key=SecretStr(secrets.token_hex(32)),
    )
    return WorkflowTestDatabase(
        admin=upgraded,
        gateway=credentials["buddy_gateway"],
        worker=credentials["buddy_workflow_worker"],
        relay=credentials["buddy_workflow_relay"],
        project_a=projects["demo-a"],
        project_b=projects["demo-b"],
        settings=settings,
    )


def workflow_auth(database: WorkflowTestDatabase, owner: str = "a") -> dict[str, str]:
    key = database.settings.fixture_auth_key
    assert key is not None
    subject = owner if owner.startswith("owner-") else f"owner-{owner}"
    return {"Authorization": f"Bearer {issue_fixture_token(key.get_secret_value(), subject)}"}


def create_workflow_goal(
    database: WorkflowTestDatabase,
    owner: str = "a",
    owner_words: str = "Review my demo repo, do not deploy.",
) -> UUID:
    from buddy.gateway.app import create_app

    project = database.project_a if owner in {"a", "owner-a"} else database.project_b
    headers = workflow_auth(database, owner)
    surface = "current" if isinstance(database, ActionTestDatabase) else "p04"
    with TestClient(
        create_app(database.settings, database.gateway, fixture_surface=surface)
    ) as client:
        draft = client.post(
            "/api/v1/intent-drafts",
            headers=headers,
            json={"project_id": str(project), "owner_words": owner_words},
        )
        assert draft.status_code == 201, draft.status_code
        response = client.post(
            "/api/v1/goals",
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={
                "project_id": str(project),
                "draft_id": draft.json()["id"],
                "expected_version": draft.json()["version"],
            },
        )
        assert response.status_code == 202, response.status_code
        return UUID(response.json()["goal_id"])


@pytest.fixture
def workflow_goal(workflow_database: WorkflowTestDatabase) -> UUID:
    return create_workflow_goal(workflow_database)


@dataclass(frozen=True)
class ActionTestDatabase(WorkflowTestDatabase):
    executor: DatabaseSettings
    provider: DatabaseSettings


@pytest.fixture
def action_database(upgraded: DatabaseSettings) -> ActionTestDatabase:
    from buddy.policy.fixtures import seed_fake_policy

    command.upgrade(Config(str(ROOT / "alembic.ini")), "0006_policy_executor")
    credentials = {}
    with connect(upgraded) as admin:
        seed_fixture_owners(admin)
        seed_fake_policy(admin)
        projects = dict(admin.execute("SELECT scope_key,id FROM identity.projects").fetchall())
        for user in (
            "buddy_gateway",
            "buddy_workflow_worker",
            "buddy_workflow_relay",
            "buddy_executor_service",
            "buddy_fake_provider",
        ):
            password = secrets.token_hex(32)
            admin.execute(
                sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(user), sql.Literal(password)
                )
            )
            credentials[user] = upgraded.model_copy(
                update={"user": user, "password": SecretStr(password)}
            )
    settings = Settings(
        env="test",
        dev_fixtures=True,
        fixture_auth_key=SecretStr(secrets.token_hex(32)),
        fixture_ingress_key=SecretStr(secrets.token_hex(32)),
    )
    return ActionTestDatabase(
        admin=upgraded,
        gateway=credentials["buddy_gateway"],
        worker=credentials["buddy_workflow_worker"],
        relay=credentials["buddy_workflow_relay"],
        project_a=projects["demo-a"],
        project_b=projects["demo-b"],
        settings=settings,
        executor=credentials["buddy_executor_service"],
        provider=credentials["buddy_fake_provider"],
    )


@dataclass(frozen=True)
class RuntimeTestDatabase(ActionTestDatabase):
    """Same trusted process credentials; no runtime or sandbox credentials."""


@pytest.fixture
def runtime_database(action_database: ActionTestDatabase) -> RuntimeTestDatabase:
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0007_runtime_evidence")
    return RuntimeTestDatabase(
        **{attr: getattr(action_database, attr) for attr in ActionTestDatabase.__dataclass_fields__}
    )


def create_runtime_goal(database: RuntimeTestDatabase, owner: str = "a") -> UUID:
    from buddy.gateway.app import create_app

    project = str(database.project_a if owner == "a" else database.project_b)
    headers = workflow_auth(database, owner)
    with TestClient(
        create_app(database.settings, database.gateway, allow_isolated_goals=True)
    ) as client:
        response = client.post(
            "/api/v1/intent-drafts",
            headers=headers,
            json={"project_id": project, "owner_words": "Review my demo repo, do not deploy."},
        )
        assert response.status_code == 201, response.status_code
        draft = response.json()
        response = client.patch(
            f"/api/v1/intent-drafts/{draft['id']}",
            params={"project_id": project},
            headers=headers,
            json={
                "expected_version": draft["version"],
                "intent": "review_repository",
                "target": "demo",
                "criteria": ["tests_pass"],
                "constraints": {"deploy": False},
            },
        )
        assert response.status_code == 200, response.status_code
        edited = response.json()
        assert edited["status"] == "DRAFT"
        response = client.post(
            "/api/v1/goals",
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={
                "project_id": project,
                "draft_id": edited["id"],
                "expected_version": edited["version"],
            },
        )
        assert response.status_code == 202, response.status_code
        return UUID(response.json()["goal_id"])


@dataclass(frozen=True)
class ArtifactTestDatabase(RuntimeTestDatabase):
    """Scoped service fixtures; never real object-store credentials."""


@pytest.fixture
def artifact_database(runtime_database: RuntimeTestDatabase) -> ArtifactTestDatabase:
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0008_memory_artifacts")
    return ArtifactTestDatabase(
        **{
            attr: getattr(runtime_database, attr)
            for attr in RuntimeTestDatabase.__dataclass_fields__
        }
    )


@dataclass(frozen=True)
class GitHubTestDatabase(ArtifactTestDatabase):
    github_reader: DatabaseSettings


@pytest.fixture
def github_database(artifact_database: ArtifactTestDatabase) -> GitHubTestDatabase:
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0009_github_publication")
    user = "buddy_fake_reader"
    password = secrets.token_hex(32)
    with connect(artifact_database.admin) as admin:
        admin.execute(
            sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(user), sql.Literal(password)
            )
        )
    return GitHubTestDatabase(
        **{
            attr: getattr(artifact_database, attr)
            for attr in ArtifactTestDatabase.__dataclass_fields__
        },
        github_reader=artifact_database.admin.model_copy(
            update={"user": user, "password": SecretStr(password)}
        ),
    )


@dataclass(frozen=True)
class LearningTestDatabase(GitHubTestDatabase):
    feed: DatabaseSettings
    stream: str
    token: str = field(repr=False)
    signing_key: str = field(repr=False)


@pytest.fixture
def learning_database(github_database: GitHubTestDatabase) -> LearningTestDatabase:
    db = github_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0011_reviewed_learning")
    user, password = "buddy_learning_feed", secrets.token_hex(32)
    with connect(db.admin) as admin:
        admin.execute(
            sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(user), sql.Literal(password)
            )
        )
        result = admin.execute(
            "INSERT INTO learning.experience_streams(project_id) VALUES (%s) RETURNING stream_id",
            (db.project_a,),
        ).fetchone()
        assert result is not None
        (stream,) = result
        admin.execute(
            """
            INSERT INTO learning.feed_delivery_offsets(consumer_id,stream_id)
            VALUES ('learner_fixture',%s)
            """,
            (stream,),
        )
    return LearningTestDatabase(
        **{name: getattr(db, name) for name in GitHubTestDatabase.__dataclass_fields__},
        feed=db.admin.model_copy(update={"user": user, "password": SecretStr(password)}),
        stream=stream,
        token=secrets.token_hex(32),
        signing_key=secrets.token_hex(32),
    )


@dataclass(frozen=True)
class LearnerTestDatabase:
    admin: DatabaseSettings
    learner: DatabaseSettings


@pytest.fixture(scope="session")
def learner_postgres(docker: None) -> Iterator[tuple[DatabaseSettings, SecretStr]]:
    # A physically separate disposable cluster, not another operational DB schema or role.
    from p09_support import learner_cluster

    with learner_cluster() as admin:
        yield admin, SecretStr(secrets.token_hex(32))


@pytest.fixture
def learner_database(learner_postgres: tuple[DatabaseSettings, SecretStr]):
    from p09_support import isolated_learner_database

    with isolated_learner_database(*learner_postgres) as db:
        yield db


@pytest.fixture
def restored_database(learner_postgres: tuple[DatabaseSettings, SecretStr]):
    from p09_support import isolated_learner_database

    with isolated_learner_database(*learner_postgres) as db:
        yield db
