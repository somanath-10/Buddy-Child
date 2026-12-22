"""Bootstrap a separately provisioned local learner PostgreSQL database."""

import hashlib
import os
import re
from pathlib import Path

import psycopg
from psycopg import sql

from child_ai.settings import database_parameters, required_secret

# Resolve from this file (src/child_ai/ in the checkout and the learner image), not
# from the process working directory.
_MIGRATIONS = tuple(
    Path(__file__).resolve().parents[2] / "migrations" / "child_ai" / file
    for file in (
        "0001_ingestion.sql",
        "0002_statistics.sql",
        "0003_snapshots.sql",
        "0004_shadow_registry.sql",
        "0005_release_lineage.sql",
    )
)
_SERVICE_ROLES = ("child_ingest", "child_snapshot_writer", "child_advice_reader")


def upgrade(
    conn: psycopg.Connection,
    password: str,
    *,
    snapshot_password: str | None = None,
    advice_password: str | None = None,
    through: int | None = None,
) -> None:
    if not conn.autocommit or not re.fullmatch(r"child_ai(?:_test_[0-9a-f]+)?", conn.info.dbname):
        raise ValueError("isolated learner database required")
    supplied = [secret for secret in (password, snapshot_password, advice_password) if secret]
    if not password or conn.info.user in _SERVICE_ROLES or len(set(supplied)) != len(supplied):
        raise ValueError("independent migration administrator and service credentials required")
    if through is not None and (type(through) is not int or not 1 <= through <= len(_MIGRATIONS)):
        raise ValueError("invalid fixture learner migration target")
    migrations = [file.read_bytes() for file in _MIGRATIONS[:through]]
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SET LOCAL log_statement = 'none'")
        cur.execute("SET LOCAL log_min_error_statement = 'panic'")
        cur.execute("SELECT pg_advisory_xact_lock(719830, 9)")
        db = sql.Identifier(conn.info.dbname)
        cur.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(db))
        for role, secret in zip(
            _SERVICE_ROLES, (password, snapshot_password, advice_password), strict=True
        ):
            ident = sql.Identifier(role)
            row = cur.execute(
                """
                SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
                    OR rolinherit OR EXISTS (
                        SELECT FROM pg_auth_members m WHERE m.member=pg_roles.oid
                    )
                FROM pg_roles WHERE rolname=%s
                """,
                (role,),
            ).fetchone()
            if row is None:
                cur.execute(
                    sql.SQL("""
                        CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
                            NOINHERIT NOREPLICATION NOBYPASSRLS
                    """).format(ident)
                )
            elif row != (False,):
                raise RuntimeError("invalid learner service role")
            if secret:
                verifier = conn.pgconn.encrypt_password(
                    secret.encode(), role.encode(), b"scram-sha-256"
                )
                cur.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        ident, sql.Literal(verifier.decode())
                    )
                )
            # Optional identities have NOLOGIN on a fresh cluster unless explicitly
            # provisioned. Do not disable cluster roles used by another learner DB.
            cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(db, ident))
        cur.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        cur.execute("CREATE SCHEMA IF NOT EXISTS learner")
        cur.execute("REVOKE ALL ON SCHEMA learner FROM PUBLIC")
        cur.execute("GRANT USAGE ON SCHEMA learner TO child_ingest")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS learner.migrations (
                version integer PRIMARY KEY,
                digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$')
            )
        """)
        cur.execute("SELECT version,digest FROM learner.migrations ORDER BY version")
        applied = cur.fetchall()
        checksums = [hashlib.sha256(item).hexdigest() for item in migrations]
        if applied != list(enumerate(checksums, start=1))[: len(applied)]:
            raise RuntimeError("learner schema migration history changed")
        for version, migration in enumerate(migrations[len(applied) :], start=len(applied) + 1):
            cur.execute(sql.SQL(migration.decode("utf-8")))
            cur.execute(
                "INSERT INTO learner.migrations(version,digest) VALUES (%s,%s)",
                (version, checksums[version - 1]),
            )


def main() -> None:
    admin = os.environ.get("CHILD_DB_ADMIN", "child_bootstrap")
    db_password = required_secret("CHILD_DB_ADMIN_PASSWORD")
    runtime_password = required_secret("CHILD_DB_PASSWORD")
    optional = tuple(
        required_secret(key) if os.getenv(key) else None
        for key in ("CHILD_SNAPSHOT_DB_PASSWORD", "CHILD_ADVICE_DB_PASSWORD")
    )
    if admin in _SERVICE_ROLES or db_password in (runtime_password, *optional):
        raise ValueError("distinct learner role credentials required")
    with psycopg.connect(
        **database_parameters(), user=admin, password=db_password, autocommit=True
    ) as conn:
        upgrade(conn, runtime_password, snapshot_password=optional[0], advice_password=optional[1])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, psycopg.Error):
        raise SystemExit("learner database migration failed") from None
