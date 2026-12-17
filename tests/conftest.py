import os
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from pydantic import SecretStr

from common.database import DatabaseSettings

ROOT = Path(__file__).resolve().parents[1]
POSTGRES_IMAGE = (
    "postgres:16.15-bookworm"
    "@sha256:5264710be20f409750ac6dc4e5706dcef929c87e241605463f0f9aefa932a8d9"
)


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
        *compose,
        "-f",
        "infrastructure/compose/compose.yml",
        "--env-file",
        str(env_file),
        "-p",
        project,
    ]
    try:
        run([*args, "up", "--build", "--wait", "--wait-timeout", "100"])
        yield args, f"http://127.0.0.1:{port}"
    finally:
        # Only the fixture's randomly named volumes and image are disposable.
        run([*args, "down", "--volumes", "--rmi", "local"])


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
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    return baseline
