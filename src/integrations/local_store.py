"""Narrow PostgreSQL connection parameters for disposable local provider fixtures."""

import re
from dataclasses import dataclass
from typing import ClassVar, Self

import psycopg
from pydantic import SecretStr
from sqlalchemy import URL, make_url
from sqlalchemy.exc import ArgumentError


@dataclass(frozen=True, slots=True, repr=False)
class LocalStore:
    role: ClassVar[str]
    host: str
    port: int
    database: str
    password: SecretStr

    @classmethod
    def local(cls, source: URL | str) -> Self:
        # Do not forward arbitrary libpq URL options or reveal parsing errors.
        try:
            url = make_url(source)
        except (ArgumentError, ValueError):
            raise ValueError("INVALID_FAKE_PROVIDER_CREDENTIAL") from None
        if (
            url.drivername not in {"postgresql", "postgresql+psycopg"}
            or url.query
            or url.username != cls.role
            or not url.password
            or len(url.password) < 32
            or url.host not in {"127.0.0.1", "db"}
            or not url.database
            or not re.fullmatch(r"buddy_(?:dev|test_[0-9a-f]+)", url.database)
            or (url.port is not None and not 1 <= url.port <= 65535)
        ):
            raise ValueError("INVALID_FAKE_PROVIDER_CREDENTIAL")
        return cls(url.host, url.port or 5432, url.database, SecretStr(url.password))

    async def connect(self) -> psycopg.AsyncConnection:
        return await psycopg.AsyncConnection.connect(
            host=self.host,
            port=self.port,
            dbname=self.database,
            user=self.role,
            password=self.password.get_secret_value(),
            connect_timeout=3,
            options="-c statement_timeout=4000 -c search_path=pg_catalog",
        )
