from alembic import context
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from common.database import DatabaseSettings


def run_migrations() -> None:
    if context.is_offline_mode():
        raise RuntimeError("P00 migrations require a local PostgreSQL connection")
    engine = create_engine(
        DatabaseSettings().url(),
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={
            "connect_timeout": 5,
            "options": "-c lock_timeout=5000 -c statement_timeout=30000",
        },
    )
    try:
        with engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(719830, 0)"))
            context.configure(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
