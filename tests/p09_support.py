"""Isolated learner PostgreSQL and authenticated local HTTP fixtures."""

import asyncio
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import POSTGRES_IMAGE, ROOT, LearnerTestDatabase, connect, run
from p08_support import publication
from psycopg import sql
from pydantic import SecretStr

from buddy.workflows.contracts import FinishRequest
from common.database import DatabaseSettings

FEED_PATH = "/internal/v1/learning/streams"
CONSUMER = "learner_fixture"


def rows(db, query, *args):
    with connect(db.admin) as conn:
        return conn.execute(query, args).fetchall()


def ack_for(entry, *, consumer=CONSUMER):
    event = entry["event"]
    return {
        "schema_version": 2,
        "consumer_id": consumer,
        "stream_id": event["stream_id"],
        "through_seq": entry["seq"],
        "last_event_id": event["event_id"],
        "last_event_digest": entry["digest"],
    }


async def verified_fixture_goal(p):
    """Run isolated patch/verify, then only the two separately approved fake effects."""
    goal = await p.create()
    for _ in range(2):
        action = await p.propose(goal, approve=True)
        assert await p.executor.execute(str(action)) == "SUCCEEDED"
    return goal, FinishRequest(str(goal), 1, "VERIFY")


def create_events(db, encrypted_blobs):
    """Complete one fixture goal via Verification; never seed fabricated outbox rows."""

    async def scenario():
        async with publication(db, encrypted_blobs) as p:
            goal, request = await verified_fixture_goal(p)
            assert await p.activities.finish_goal(request) == "COMPLETED"
            return goal

    return asyncio.run(scenario())


@contextmanager
def learner_cluster():
    container = f"buddy-p09-child-pg-{uuid4().hex[:10]}"
    password = secrets.token_hex(32)
    run(
        [
            "docker",
            "run",
            "--detach",
            "--name",
            container,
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
        host, port = run(["docker", "port", container, "5432/tcp"]).rsplit(":", 1)
        admin = DatabaseSettings(
            host=host,
            port=int(port),
            name="postgres",
            user="postgres",
            password=SecretStr(password),
        )
        deadline = time.monotonic() + 40
        while True:
            try:
                with connect(admin):
                    break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    pytest.fail("separate learner PostgreSQL did not accept a TCP connection")
                time.sleep(0.15)
        yield admin
    finally:
        run(["docker", "rm", "--force", "--volumes", container])


@contextmanager
def isolated_learner_database(cluster_admin, password, *, through: int | None = 3):
    from child_ai.migrate import upgrade

    name = f"child_ai_test_{uuid4().hex[:12]}"
    with connect(cluster_admin, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    admin = cluster_admin.model_copy(update={"name": name})
    try:
        with connect(admin, autocommit=True) as conn:
            upgrade(conn, password.get_secret_value(), through=through)
        yield LearnerTestDatabase(
            admin=admin,
            learner=admin.model_copy(update={"user": "child_ingest", "password": password}),
        )
    finally:
        with connect(cluster_admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@contextmanager
def feed_process(db):
    """Run the actual authenticated ASGI feed in a separate local process."""
    from child_ai.ingestion.pull_worker import FeedClient, FeedUnavailable

    # The service is only ever started on the current schema, after the migration job.
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    settings = db.feed
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(16)
        port = listener.getsockname()[1]
        env = {
            "PATH": os.environ["PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
            "BUDDY_DB_HOST": settings.host,
            "BUDDY_DB_PORT": str(settings.port),
            "BUDDY_DB_NAME": settings.name,
            "BUDDY_DB_USER": settings.user,
            "BUDDY_DB_PASSWORD": settings.password.get_secret_value(),
            "BUDDY_LEARNING_CONSUMER": CONSUMER,
            "BUDDY_LEARNING_TOKEN": db.token,
            "BUDDY_LEARNING_SIGNING_KEY": db.signing_key,
        }
        with subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "buddy.learning_boundary.service:create_app",
                "--factory",
                "--fd",
                str(listener.fileno()),
                "--no-access-log",
                "--no-proxy-headers",
            ],
            env=env,
            pass_fds=(listener.fileno(),),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as process:
            try:
                client = FeedClient("127.0.0.1", port, db.token, db.signing_key)
                # The inherited socket is already bound. Wait for Uvicorn, not just listen().
                deadline = time.monotonic() + 12
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        status, _ = client.request("GET", f"{FEED_PATH}?limit=50")
                    except (OSError, FeedUnavailable):
                        time.sleep(0.05)
                        continue
                    if status == 200:
                        break
                    time.sleep(0.05)
                else:
                    pytest.fail("isolated learning feed did not serve authenticated streams")
                yield client
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
