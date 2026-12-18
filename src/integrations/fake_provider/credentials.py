"""Local secrets port. No provider URL is derived from a proposal or from task data."""

import os

from sqlalchemy import URL

from integrations.local_store import LocalStore

_ROLE = "buddy_fake_provider"


def executor_credential() -> URL:
    password = os.getenv("BUDDY_LOCAL_FAKE_PROVIDER_PASSWORD")
    if (
        os.getenv("BUDDY_ENV") not in {"dev", "test"}
        or os.getenv("BUDDY_DB_USER") != "buddy_executor_service"
        or os.getenv("BUDDY_ENABLE_FAKE_EXECUTOR") != "1"
        or os.getenv("BUDDY_FAKE_ADAPTERS", "true") != "true"
        or os.getenv("BUDDY_PROTECTED_WRITES", "false") != "false"
        or not password
        or password == os.getenv("BUDDY_DB_PASSWORD")
    ):
        raise RuntimeError("FAKE_PROVIDER_DISABLED")
    try:
        port = int(os.getenv("BUDDY_DB_PORT", "5432"))
    except ValueError:
        raise RuntimeError("INVALID_FAKE_PROVIDER_PORT") from None
    return URL.create(
        "postgresql+psycopg",
        username=_ROLE,
        password=password,
        host=os.getenv("BUDDY_DB_HOST"),
        port=port,
        database=os.getenv("BUDDY_DB_NAME"),
    )


class FixtureCredential(LocalStore):
    role = _ROLE
