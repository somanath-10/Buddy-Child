import datetime as dt
import hashlib
import json
import uuid
from contextvars import ContextVar

from .constants import HERE


class PermissionDenied(RuntimeError):
    pass


def terminal_text(value):
    return "".join(
        c if c in "\n\t" or (ord(c) >= 32 and ord(c) != 127) else f"\\x{ord(c):02x}" for c in str(value)
    )


def terminal_answer(prompt):
    with open("/dev/tty", "r") as reader, open("/dev/tty", "w") as writer:
        writer.write(prompt)
        writer.flush()
        return reader.readline().strip()


def terminal_approve(action, details):
    """Fail closed; only a fresh response from the human's controlling TTY can approve."""
    token = "approve " + uuid.uuid4().hex[:8]
    description = json.dumps(details, indent=2, ensure_ascii=True)
    decision = "denied"
    try:
        # Never read approvals from stdin, model output, environment variables, or files.
        prompt = "\n=== PERMISSION REQUIRED ===\n" + action + "\n" + description + "\n"
        prompt += f"Type exactly '{token}' to allow this one action. Anything else stops the run:\n> "
        if terminal_answer(prompt) == token:
            decision = "approved"
    except OSError as exc:
        raise PermissionDenied(
            "No interactive approval terminal is available; action was not executed."
        ) from exc
    (HERE / ".runtime" / "control").mkdir(parents=True, exist_ok=True)
    record = {
        "time": dt.datetime.now().isoformat(),
        "action": action,
        "details_sha256": hashlib.sha256(description.encode()).hexdigest(),
        "decision": decision,
    }
    try:
        with (HERE / ".runtime" / "control" / "permissions.jsonl").open("a") as f:
            f.write(json.dumps(record) + "\n")
    except OSError as exc:
        raise PermissionDenied("Could not record the approval; action was not executed.") from exc
    if decision != "approved":
        raise PermissionDenied("You denied the action. The run has stopped; no alternate tool will be tried.")


GATE = ContextVar("approval_gate", default=terminal_approve)


def approve(action, details):
    GATE.get()(action, details)
