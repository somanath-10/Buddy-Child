"""Provision the runtime logins in the disposable local environment."""

import os

import psycopg
from alembic import command
from alembic.config import Config
from psycopg import sql

from buddy.gateway.settings import Settings
from buddy.identity.fixtures import seed_fixture_owners
from buddy.policy.fixtures import seed_fake_policy
from common.database import DatabaseSettings


def main() -> None:
    settings = Settings()
    database = DatabaseSettings()
    credentials = {
        "buddy_gateway": os.environ["BUDDY_LOCAL_GATEWAY_PASSWORD"],
        "buddy_workflow_worker": os.environ["BUDDY_LOCAL_WORKER_PASSWORD"],
        "buddy_workflow_relay": os.environ["BUDDY_LOCAL_RELAY_PASSWORD"],
        "buddy_executor_service": os.environ["BUDDY_LOCAL_EXECUTOR_PASSWORD"],
        "buddy_fake_provider": os.environ["BUDDY_LOCAL_FAKE_PROVIDER_PASSWORD"],
        "buddy_fake_reader": os.environ["BUDDY_LOCAL_FAKE_READER_PASSWORD"],
    }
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
    command.upgrade(Config("alembic.ini"), "head")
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
