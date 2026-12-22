"""Generate per-stack disposable credentials outside the source tree."""

import argparse
import fcntl
import os
import secrets
import stat
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL_KEYS = (
    "BUDDY_LOCAL_POSTGRES_PASSWORD",
    "BUDDY_LOCAL_GATEWAY_PASSWORD",
    "BUDDY_LOCAL_WORKER_PASSWORD",
    "BUDDY_LOCAL_RELAY_PASSWORD",
    "BUDDY_LOCAL_EXECUTOR_PASSWORD",
    "BUDDY_LOCAL_FAKE_PROVIDER_PASSWORD",
    "BUDDY_LOCAL_FAKE_READER_PASSWORD",
    "BUDDY_LOCAL_LEARNING_FEED_PASSWORD",
    "BUDDY_LOCAL_CHILD_POSTGRES_PASSWORD",
    "BUDDY_LOCAL_CHILD_INGEST_PASSWORD",
    "BUDDY_LEARNING_TOKEN",
    "BUDDY_LEARNING_SIGNING_KEY",
    "BUDDY_LOCAL_SHADOW_OBSERVER_PASSWORD",
    "BUDDY_LOCAL_SHADOW_SUBMITTER_PASSWORD",
    "BUDDY_LOCAL_CHILD_SNAPSHOT_PASSWORD",
    "BUDDY_LOCAL_CHILD_ADVICE_PASSWORD",
    "BUDDY_LOCAL_ADVICE_TOKEN",
    "BUDDY_LOCAL_ADVICE_SIGNING_KEY",
    "BUDDY_LOCAL_NOTIFIER_SERVICE_PASSWORD",
    "BUDDY_LOCAL_NOTIFIER_FAKE_PASSWORD",
    "BUDDY_LOCAL_MONITOR_READER_PASSWORD",
    "BUDDY_LOCAL_GRAFANA_PASSWORD",
    "BUDDY_FIXTURE_AUTH_KEY",
    "BUDDY_FIXTURE_INGRESS_KEY",
    "BUDDY_LOCAL_RETENTION_PASSWORD",
)
# Added after the first installations. The migration job sets these role passwords on
# every start, and response-signing keys are held only in service memory, never in a
# volume, so one may be minted beside existing volumes without orphaning any data.
ADDABLE_KEYS = frozenset(
    {
        "BUDDY_LOCAL_RETENTION_PASSWORD",
        "BUDDY_LEARNING_SIGNING_KEY",
        "BUDDY_LOCAL_ADVICE_SIGNING_KEY",
    }
)


def create(path: Path) -> None:
    path = path.resolve()
    if path.is_relative_to(ROOT):
        raise ValueError("the Compose credential file must be outside the source tree")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = path.with_name(f".{path.name}.lock")
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        current = ""
        if path.exists():
            status = path.stat()
            if not stat.S_ISREG(status.st_mode) or status.st_mode & 0o077:
                raise PermissionError(
                    "existing local credential file must be a private regular file"
                )
            current = path.read_text()
        keys = {line.partition("=")[0] for line in current.splitlines()}
        missing = [key for key in LOCAL_KEYS if key not in keys]
        if not missing:
            return
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
            temp.write(current)
            if current and not current.endswith("\n"):
                temp.write("\n")
            for key in missing:
                temp.write(f"{key}={secrets.token_hex(32)}\n")
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    create(parser.parse_args().path)
