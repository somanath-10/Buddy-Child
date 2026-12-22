"""Only a storage error that can clear on retry is classified TRANSIENT."""

import pytest
from sqlalchemy import exc

from buddy.goals.workflow import storage_failure

pytestmark = pytest.mark.unit


class ServerError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("synthetic")
        self.sqlstate = sqlstate


@pytest.mark.gate("P04-T03")
@pytest.mark.parametrize(
    ("error", "transient"),
    [
        (exc.DBAPIError("SELECT 1", {}, ServerError("40001")), True),
        (exc.DBAPIError("SELECT 1", {}, ServerError("08006")), True),
        (exc.DBAPIError("SELECT 1", {}, ServerError("23505")), False),
        (exc.OperationalError("SELECT 1", {}, Exception("connection lost")), True),
        (exc.InterfaceError("SELECT 1", {}, Exception("connection closed")), True),
        (exc.DBAPIError("SELECT 1", {}, Exception("x"), connection_invalidated=True), True),
        (exc.TimeoutError("pool exhausted"), True),
        (exc.DisconnectionError("gone"), True),
        # Python-side errors repeat on every attempt.
        (exc.NoResultFound("no row"), False),
        (exc.MultipleResultsFound("two rows"), False),
        (exc.ArgumentError("bad argument"), False),
        (exc.ProgrammingError("SELECT 1", {}, Exception("x")), False),
    ],
)
def test_storage_failure_retries_only_recoverable_errors(error, transient):
    failure = storage_failure(error)
    assert failure.message == "STORAGE_UNAVAILABLE"
    assert (failure.type, failure.non_retryable) == (
        ("TRANSIENT", False) if transient else ("INVALID", True)
    )
    assert "synthetic" not in str(failure) and "SELECT" not in str(failure)
