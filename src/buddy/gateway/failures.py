"""Classify and log database failures without message text, parameters or bodies."""

import json
import logging
import re

from fastapi import Request
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout

logger = logging.getLogger("uvicorn.error")
# Connection, transaction rollback (serialization, deadlock), resources, lock and
# statement timeouts, operator intervention. A repeat of the same request may succeed.
_TRANSIENT_CLASSES = frozenset({"08", "40", "53", "55", "57"})


def sqlstate(error: SQLAlchemyError) -> str | None:
    value = getattr(error.orig, "sqlstate", None) if isinstance(error, DBAPIError) else None
    return value if isinstance(value, str) and re.fullmatch(r"[0-9A-Z]{5}", value) else None


def is_transient(error: SQLAlchemyError) -> bool:
    if isinstance(error, PoolTimeout):
        return True
    if not isinstance(error, DBAPIError):
        return False
    state = sqlstate(error)
    if state is not None:
        return error.connection_invalidated or state[:2] in _TRANSIENT_CLASSES
    # A connection that never opened, or was lost, carries no SQLSTATE.
    return error.connection_invalidated or isinstance(error, (OperationalError, InterfaceError))


def log_failure(event: str, request: Request, error: Exception) -> None:
    cause = error.orig if isinstance(error, DBAPIError) and error.orig is not None else error
    logger.error(
        json.dumps(
            {
                "event": event,
                "request_id": request.state.request_id,
                "error": type(cause).__name__,
                "sqlstate": sqlstate(error) if isinstance(error, SQLAlchemyError) else None,
                # The registered template, never the requested path or its identifiers.
                "route": getattr(request.scope.get("route"), "path", None),
            }
        )
    )
