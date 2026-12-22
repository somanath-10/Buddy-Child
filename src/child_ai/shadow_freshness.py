"""One-shot diagnostic of a reviewed L0 model against explicitly named learner cursors."""

import argparse
import re
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

from child_ai.engine.rank import RankPolicy
from child_ai.settings import database_parameters, require_learner_l0, required_secret
from child_ai.snapshots import staged_model, stream_scope
from common.experience import canonical


def _scope(streams: Sequence[str]) -> list[str]:
    return stream_scope(streams, "INVALID_FRESHNESS_SCOPE")


def inspect_freshness(conn: psycopg.Connection[Any], streams: Sequence[str]) -> dict[str, Any]:
    """Report a point-in-time comparison, not advice or permission to stage or release."""
    require_learner_l0()
    ids = _scope(streams)
    if not conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("FRESHNESS_REQUIRES_DEDICATED_CONNECTION")
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL statement_timeout='3s'")
        pointer = conn.execute(
            "SELECT clock_timestamp(),generation FROM learner.snapshot_pointer WHERE slot"
        ).fetchone()
        if pointer is None:
            raise ValueError("INVALID_SNAPSHOT_POINTER")
        now, generation = pointer
        cursors = dict(
            conn.execute(
                "SELECT stream_id,through_seq FROM learner.cursors WHERE stream_id=ANY(%s::text[])",
                (ids,),
            ).fetchall()
        )
        result = {
            "schema_version": 1,
            "scope": "local_learner_cursors_only",
            # The snapshot operator has no quarantine or upstream feed access.
            "upstream_delivery_checked": False,
            "quarantine_checked": False,
            "checked_at": now.isoformat(),
            "generation": generation,
            "learner_cursors": [{"stream_id": s, "seq": cursors.get(s)} for s in ids],
        }
        if len(cursors) != len(ids):
            return {**result, "status": "unknown_stream"}
        # Use the P11 reviewed serving view: never revive a tombstoned or merely staged model.
        active = conn.execute(
            """
            SELECT r.learner_version,r.data_as_of,r.available_at,c.candidate_id,c.evidence_digest
            FROM learner.read_snapshot() r JOIN learner.shadow_candidates c USING(learner_version)
            WHERE c.status='SHADOW_ACTIVE' AND c.gate_reason='clear'
            """
        ).fetchone()
        if active is None:
            return {**result, "status": "no_visible_reviewed_snapshot"}
        version, data_as_of, available_at, candidate, evidence_hash = active
        if not data_as_of <= available_at <= now or candidate != "candidate_" + evidence_hash:
            raise ValueError("INVALID_RELEASE_RECEIPT")
        # Verifies the model's canonical bytes, aggregates and code/config/schema compatibility.
        try:
            manifest, _ = staged_model(conn, version)
        except ValueError:
            # Typically a model staged by different learner code: it cannot serve advice.
            raise ValueError("REVIEWED_SNAPSHOT_INCOMPATIBLE") from None
        marks = {mark["stream_id"]: mark["seq"] for mark in manifest["watermarks"]}
        if cursors.keys() != marks.keys():
            return {**result, "status": "scope_mismatch"}
        if any(cursors[s] < marks[s] for s in ids):
            raise ValueError("SNAPSHOT_AHEAD_OF_LOCAL_CURSOR")
        expired = now - data_as_of > timedelta(seconds=RankPolicy().max_staleness_seconds)
        lag = any(cursors[s] > marks[s] for s in ids)
        return {
            **result,
            "status": "expired" if expired else "behind" if lag else "current_at_local_cursors",
            "learner_version": version,
            "candidate_id": candidate,
            "evidence_sha256": evidence_hash,
            "data_sha256": manifest["data_sha256"],
            "state_sha256": manifest["state_sha256"],
            "data_as_of": data_as_of.isoformat(),
            "available_at": available_at.isoformat(),
            "snapshot_watermarks": manifest["watermarks"],
            "events_behind": {s: cursors[s] - marks[s] for s in ids},
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stream", action="append", required=True, help="approved fixture stream")
    args = parser.parse_args()
    require_learner_l0()
    ids = _scope(args.stream)
    with psycopg.connect(
        **database_parameters(),
        user="child_snapshot_writer",
        password=required_secret("CHILD_SNAPSHOT_DB_PASSWORD"),
        options="-c default_transaction_read_only=on",
        autocommit=True,
    ) as conn:
        print(canonical(inspect_freshness(conn, ids)).decode("utf-8"))


def failure_reason(error: BaseException) -> str:
    """A fixed, value-free reason: our own error codes or a PostgreSQL SQLSTATE only."""
    if isinstance(error, ValueError) and re.fullmatch(r"[A-Z][A-Z_]{2,63}", str(error)):
        return str(error)
    if isinstance(error, psycopg.Error):
        state = error.sqlstate
        if state is not None and re.fullmatch(r"[0-9A-Z]{5}", state):
            return f"DATABASE_ERROR_{state}"
        return "DATABASE_UNAVAILABLE"
    return "INVALID_CONFIGURATION"


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RecursionError, psycopg.Error) as error:
        raise SystemExit(f"learner freshness check failed: {failure_reason(error)}") from None
