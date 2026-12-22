"""Provision the runtime logins in the disposable local environment."""

import os
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config
from psycopg import sql

from buddy.gateway.settings import Settings
from buddy.identity.fixtures import seed_fixture_owners
from buddy.policy.fixtures import seed_fake_policy
from common.database import DatabaseSettings

REQUIRED = {
    "buddy_gateway": "BUDDY_LOCAL_GATEWAY_PASSWORD",
    "buddy_workflow_worker": "BUDDY_LOCAL_WORKER_PASSWORD",
    "buddy_workflow_relay": "BUDDY_LOCAL_RELAY_PASSWORD",
    "buddy_executor_service": "BUDDY_LOCAL_EXECUTOR_PASSWORD",
    "buddy_fake_provider": "BUDDY_LOCAL_FAKE_PROVIDER_PASSWORD",
    "buddy_fake_reader": "BUDDY_LOCAL_FAKE_READER_PASSWORD",
}


def alembic_config() -> Path:
    """BUDDY_ALEMBIC_CONFIG, else the source checkout's file, else the working directory's."""
    configured = os.getenv("BUDDY_ALEMBIC_CONFIG")
    candidates = (
        [Path(configured)]
        if configured
        else [Path(__file__).resolve().parents[2] / "alembic.ini", Path.cwd() / "alembic.ini"]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise RuntimeError("alembic.ini not found; set BUDDY_ALEMBIC_CONFIG")


def main() -> None:
    settings = Settings()
    database = DatabaseSettings()
    missing = sorted(name for name in REQUIRED.values() if not os.getenv(name))
    if missing:
        raise RuntimeError("local migration credentials are required: " + ", ".join(missing))
    credentials = {role: os.environ[name] for role, name in REQUIRED.items()}
    for role, key in {
        "buddy_learning_feed": "BUDDY_LOCAL_LEARNING_FEED_PASSWORD",
        "buddy_shadow_submitter": "BUDDY_LOCAL_SHADOW_SUBMITTER_PASSWORD",
        "buddy_shadow_observer": "BUDDY_LOCAL_SHADOW_OBSERVER_PASSWORD",
        "buddy_notifier_service": "BUDDY_LOCAL_NOTIFIER_SERVICE_PASSWORD",
        "buddy_notifier_fake": "BUDDY_LOCAL_NOTIFIER_FAKE_PASSWORD",
        "buddy_monitor_reader": "BUDDY_LOCAL_MONITOR_READER_PASSWORD",
        "buddy_retention_service": "BUDDY_LOCAL_RETENTION_PASSWORD",
    }.items():
        password = os.getenv(key)
        if password:
            credentials[role] = password
    if not all(credentials.values()) or database.password is None:
        raise RuntimeError("local migration credentials are required")
    passwords = {*credentials.values(), database.password.get_secret_value()}
    if len(passwords) != len(credentials) + 1:
        raise RuntimeError("local database roles require distinct credentials")
    command.upgrade(Config(str(alembic_config())), "head")
    with psycopg.connect(
        host=database.host,
        port=database.port,
        dbname=database.name,
        user=database.user,
        password=database.password.get_secret_value(),
        connect_timeout=5,
    ) as connection:
        # Derive a SCRAM verifier locally and keep credential rotation out of server logs.
        connection.execute("SET LOCAL log_min_error_statement = 'panic'")
        connection.execute("SET LOCAL log_statement = 'none'")
        for role, password in credentials.items():
            verifier = connection.pgconn.encrypt_password(
                password.encode(), role.encode(), b"scram-sha-256"
            )
            connection.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(verifier.decode())
                )
            )
        if settings.dev_fixtures:
            seed_fixture_owners(connection)
            if os.getenv("BUDDY_P05_FIXTURES", "").lower() == "true":
                seed_fake_policy(connection)
    print("Local schema is at Alembic head.")


if __name__ == "__main__":
    main()
