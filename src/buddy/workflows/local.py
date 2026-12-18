"""Only the disposable development stack and loopback fixtures are admitted for private workers."""

import os
from typing import Literal

from buddy.gateway.settings import Settings
from buddy.workflows.contracts import TASK_QUEUE
from common.database import DatabaseSettings


def local_process(
    role: Literal["buddy_workflow_relay", "buddy_workflow_worker", "buddy_executor_service"],
) -> tuple[DatabaseSettings, str, str]:
    Settings()  # Require dev/test, fake adapters and no deferred privileges.
    database = DatabaseSettings()
    address = os.getenv("BUDDY_TEMPORAL_ADDRESS", "127.0.0.1:7233")
    queue = os.getenv("BUDDY_TEMPORAL_TASK_QUEUE", TASK_QUEUE)
    host, _, port = address.rpartition(":")
    if (
        host not in {"127.0.0.1", "temporal"}
        or not port.isascii()
        or not port.isdecimal()
        or len(port) > 5
        or not 1 <= int(port) <= 65535
        or database.user != role
        or database.host not in {"127.0.0.1", "db"}
        or not queue.strip()
    ):
        raise RuntimeError("INVALID_LOCAL_WORKFLOW_CONFIGURATION")
    return database, address, queue
