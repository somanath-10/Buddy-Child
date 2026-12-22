"""Audited local operator actions for the private learning feed.

Every action is a dry run unless --apply is given, needs an explicit approval ID
or reviewed evidence digest, and connects as the one restricted role that owns it.
Those roles are NOLOGIN until an administrator deliberately enables one.
"""

import argparse
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from pydantic import SecretBytes

from buddy.learning_boundary.archive import checkpoint, read_private
from buddy.learning_boundary.scrubber import scrub_outcome
from buddy.verification.corrections import apply_review
from common.database import DatabaseSettings

CONSUMER = "learner_fixture"
_ROLES = {
    "streams": "buddy_learning_operator",
    "enroll": "buddy_learning_operator",
    "quarantined": "buddy_learning_operator",
    "retry-quarantined": "buddy_learning_operator",
    "correct": "buddy_learning_reviewer",
    "checkpoint": "buddy_learning_archive",
}
_STREAM = re.compile(r"stream_[0-9a-f]{32}")
_EVENT = re.compile(r"event_[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_VERDICT = {"true": True, "false": False, "unknown": None}


def _matching(pattern: re.Pattern[str]) -> Callable[[str], str]:
    def parse(value: str) -> str:
        if not pattern.fullmatch(value):
            raise argparse.ArgumentTypeError("invalid identifier")
        return value

    return parse


def _approval(value: str) -> UUID:
    approval = UUID(value)
    if not approval.int:
        raise argparse.ArgumentTypeError("a non-zero approval ID is required")
    return approval


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)

    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        return commands.add_parser(name, help=help_text)

    streams = command("streams", "read one project's opaque stream and delivery offsets")
    streams.add_argument("--project-id", type=UUID, required=True)
    enroll = command("enroll", "let the learner consumer read one stream")
    enroll.add_argument("--stream", type=_matching(_STREAM), required=True)
    listed = command("quarantined", "list opaque events held by the scrubber")
    listed.add_argument("--stream", type=_matching(_STREAM), required=True)
    listed.add_argument("--limit", type=int, default=50)
    retry = command("retry-quarantined", "publish one held event after a scrubber fix")
    retry.add_argument("--event", type=_matching(_EVENT), required=True)
    correct = command("correct", "append a reviewed correction or tombstone")
    correct.add_argument("--event", type=_matching(_EVENT), required=True)
    correct.add_argument("--revision", type=int, required=True)
    correct.add_argument("--reason", required=True)
    correct.add_argument("--evidence-digest", type=_matching(_DIGEST), required=True)
    for name in ("test", "criteria", "security"):
        correct.add_argument(f"--{name}", choices=tuple(_VERDICT), default="unknown")
    archive = command("checkpoint", "archive an acknowledged prefix and move the replay floor")
    archive.add_argument("--stream", type=_matching(_STREAM), required=True)
    archive.add_argument("--through", type=int, required=True)
    archive.add_argument("--output", type=Path, required=True)
    archive.add_argument("--key-file", type=Path, required=True)
    for item in (enroll, retry, archive):
        item.add_argument("--approval-id", type=_approval, required=True)
    for item in (enroll, retry, correct, archive):
        item.add_argument("--apply", action="store_true", help="act; otherwise only check")
    return result


def _streams(conn: psycopg.Connection[Any], args: argparse.Namespace) -> str:
    rows = conn.execute("SELECT * FROM learning.operator_streams(%s)", (args.project_id,))
    lines = [
        f"{stream} high_watermark={high} retention_floor={floor} "
        f"enrolled={str(through is not None).lower()} acknowledged={through or 0} "
        f"quarantined={held}"
        for stream, high, floor, through, held in rows
    ]
    return "\n".join(lines) or "no learning stream"


def _enroll(conn: psycopg.Connection[Any], args: argparse.Namespace) -> str:
    row = conn.execute(
        "SELECT learning.enroll_stream(%s,%s,%s)", (CONSUMER, args.stream, args.approval_id)
    ).fetchone()
    return "enrolled" if row == (True,) else "already enrolled; nothing changed"


def _quarantined(conn: psycopg.Connection[Any], args: argparse.Namespace) -> str:
    rows = conn.execute(
        "SELECT * FROM learning.quarantined_events(%s,%s)", (args.stream, args.limit)
    ).fetchall()
    return "\n".join(f"{event} {held.isoformat()}" for event, held in rows) or "none"


def _retry(conn: psycopg.Connection[Any], args: argparse.Namespace) -> str:
    row = conn.execute("SELECT learning.quarantined_candidate(%s)", (args.event,)).fetchone()
    if row is None or row[0] is None:
        raise ValueError("QUARANTINE_NOT_FOUND")
    # Still fails here if the scrubber's reason for holding it has not been fixed.
    payload = scrub_outcome(row[0]).decode()
    seq = conn.execute(
        "SELECT learning.retry_quarantined(%s,%s,%s)", (args.event, payload, args.approval_id)
    ).fetchone()
    if seq is None:
        raise ValueError("RETRY_RECEIPT_MISSING")
    return f"published at sequence {seq[0]}"


def _correct(conn: psycopg.Connection[Any], args: argparse.Namespace) -> str:
    entry = apply_review(
        conn,
        args.event,
        args.revision,
        reason=args.reason,
        evidence_digest=args.evidence_digest,
        predicates=(_VERDICT[args.test], _VERDICT[args.criteria], _VERDICT[args.security]),
    )
    return f"{entry['event']['event_type']} at sequence {entry['seq']}"


def _checkpoint(conn: psycopg.Connection[Any], args: argparse.Namespace) -> str:
    key = SecretBytes(read_private(args.key_file))
    if len(key.get_secret_value()) != 32:
        raise ValueError("INVALID_ARCHIVE_KEY")
    if not args.apply:
        # Reads the same prefix checkpoint() seals. Writes no file and moves no floor.
        with conn.transaction():
            rows = conn.execute(
                "SELECT seq FROM learning.archivable_prefix(%s,%s)", (args.stream, args.through)
            ).fetchall()
        if len(rows) != args.through:
            raise ValueError("ARCHIVE_SEQUENCE_MISMATCH")
        return f"{len(rows)} acknowledged events can be archived"
    receipt = checkpoint(
        conn,
        args.stream,
        args.through,
        key=key,
        path=args.output,
        approval_id=args.approval_id,
    )
    return f"archived through {receipt.through} blob_sha256={receipt.blob_digest}"


_ACTIONS: dict[str, Callable[[psycopg.Connection[Any], argparse.Namespace], str]] = {
    "streams": _streams,
    "enroll": _enroll,
    "quarantined": _quarantined,
    "retry-quarantined": _retry,
    "correct": _correct,
    "checkpoint": _checkpoint,
}


def run(conn: psycopg.Connection[Any], args: argparse.Namespace) -> str:
    """The dry run performs the same checks, then rolls its transaction back."""
    if not conn.autocommit:
        raise ValueError("OPERATOR_REQUIRES_DEDICATED_CONNECTION")
    action = _ACTIONS[args.command]
    if args.command == "checkpoint":  # Owns its transactions around the file write.
        result = action(conn, args)
    else:
        with conn.transaction():
            result = action(conn, args)
            if not getattr(args, "apply", True):
                raise psycopg.Rollback
    return result if getattr(args, "apply", True) else f"DRY RUN, nothing changed: {result}"


def main() -> None:
    args = parser().parse_args()
    settings = DatabaseSettings()
    if settings.user != _ROLES[args.command] or settings.password is None:
        raise ValueError("this action needs its own restricted database role")
    if os.getenv("PGOPTIONS"):
        raise ValueError("ambient PostgreSQL options are not accepted")
    with psycopg.connect(
        host=settings.host,
        port=settings.port,
        dbname=settings.name,
        user=settings.user,
        password=settings.password.get_secret_value(),
        autocommit=True,
        connect_timeout=5,
    ) as conn:
        print(run(conn, args))


if __name__ == "__main__":
    try:
        main()
    except psycopg.Error as error:
        # SQL raises fixed codes; anything else could quote row contents.
        code = str(error.diag.message_primary or "")
        safe = code if re.fullmatch(r"[A-Z_]{3,64}", code) else "DATABASE_REJECTED"
        raise SystemExit(f"learning operator action failed: {safe}") from None
    except (ValueError, OSError, RuntimeError):
        raise SystemExit("learning operator action failed") from None
