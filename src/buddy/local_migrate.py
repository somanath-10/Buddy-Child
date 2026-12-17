"""Provision the gateway login in the disposable local environment."""

import os

import psycopg
from alembic import command
from alembic.config import Config
from psycopg import sql

from buddy.gateway.settings import Settings
from common.database import DatabaseSettings


def main() -> None:
    Settings()
    database = DatabaseSettings()
    password = os.environ["BUDDY_LOCAL_GATEWAY_PASSWORD"]
    if not password or database.password is None:
        raise RuntimeError("local migration credentials are required")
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
        verifier = connection.pgconn.encrypt_password(
            password.encode(), b"buddy_gateway", b"scram-sha-256"
        )
        connection.execute(
            sql.SQL("ALTER ROLE buddy_gateway PASSWORD {}").format(sql.Literal(verifier.decode()))
        )
    print("Local schema is at Alembic head.")


if __name__ == "__main__":
    main()
