"""Configuration for the isolated learner only."""

import os
import re
from typing import TypedDict

from common.trust import require_l0


class DatabaseParameters(TypedDict):
    host: str
    port: int
    dbname: str
    connect_timeout: int


def database_parameters() -> DatabaseParameters:
    name = os.environ.get("CHILD_DB_NAME", "child_ai")
    if not re.fullmatch(r"child_ai(?:_test_[0-9a-f]+)?", name):
        raise ValueError("isolated learner database required")
    host = os.environ.get("CHILD_DB_HOST", "child-db")
    if host not in {"child-db", "127.0.0.1"}:
        raise ValueError("unapproved learner database endpoint")
    return {
        "host": host,
        "port": port_number("CHILD_DB_PORT", 5432),
        "dbname": name,
        "connect_timeout": 3,
    }


def required_secret(key: str) -> str:
    token = os.environ.get(key, "")
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        raise ValueError("invalid learner credential configuration")
    return token


def port_number(key: str, default: int) -> int:
    port = int(os.environ.get(key, str(default)))
    if not 1 <= port <= 65535:
        raise ValueError("invalid learner port configuration")
    return port


def require_learner_l0() -> None:
    require_l0(os.environ.get("CHILD_LEARNER_TRUST_LEVEL", "L0"))
