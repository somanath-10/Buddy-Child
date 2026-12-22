"""The learner owns only transactionally applied, scrubbed feed state."""

import re
from collections.abc import Callable
from typing import Any, Literal

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from common.experience import digest, validate_entry

ApplyResult = Literal["applied", "duplicate", "gap", "quarantined", "blocked"]
QuarantineCode = Literal[
    "INVALID_ENVELOPE", "IDENTITY_CONFLICT", "INVALID_LINEAGE", "INVALID_PAGE", "LINEAGE_MISMATCH"
]


def _require_stream(stream_id: str) -> None:
    if not re.fullmatch(r"stream_[0-9a-f]{32}", stream_id):
        raise ValueError("invalid configured learner stream")


class Store:
    def __init__(self, conn: psycopg.Connection, *, precommit: Callable[[], None] | None = None):
        if not conn.autocommit:
            raise ValueError("learner store must own its transaction")
        self._conn = conn
        self._precommit = precommit

    def _require_idle(self) -> None:
        if self._conn.info.transaction_status != TransactionStatus.IDLE:
            raise ValueError("learner requires an independent transaction")

    def cursor(self, stream_id: str) -> int:
        row = self._conn.execute(
            "SELECT through_seq FROM learner.cursors WHERE stream_id=%s", (stream_id,)
        ).fetchone()
        return int(row[0]) if row else 0

    def blocked(self, stream_id: str) -> bool:
        return (
            self._conn.execute(
                "SELECT 1 FROM learner.quarantine WHERE stream_id=%s", (stream_id,)
            ).fetchone()
            is not None
        )

    def lineage_mismatch(self, stream_id: str) -> bool:
        """A blocked stream whose already-applied history differs from the feed's."""
        return (
            self._conn.execute(
                "SELECT 1 FROM learner.quarantine WHERE stream_id=%s AND code='LINEAGE_MISMATCH'",
                (stream_id,),
            ).fetchone()
            is not None
        )

    def _locked_cursor(self, stream_id: str) -> int:
        self._conn.execute(
            "INSERT INTO learner.cursors(stream_id) VALUES (%s) ON CONFLICT DO NOTHING",
            (stream_id,),
        )
        row = self._conn.execute(
            "SELECT through_seq FROM learner.cursors WHERE stream_id=%s FOR UPDATE", (stream_id,)
        ).fetchone()
        if row is None:
            raise RuntimeError("missing learner cursor")
        return int(row[0])

    def _quarantine(self, stream_id: str, through: int, code: QuarantineCode) -> ApplyResult:
        self._conn.execute(
            """
            INSERT INTO learner.quarantine(stream_id,at_seq,code) VALUES (%s,%s,%s)
            ON CONFLICT DO NOTHING
            """,
            (stream_id, through + 1, code),
        )
        return "quarantined"

    def reject_lineage(self, stream_id: str) -> None:
        """Stop for review. The applied cursor and contributions are never rewound here."""
        self._reject(stream_id, "LINEAGE_MISMATCH")

    def reject_page(self, stream_id: str) -> None:
        self._reject(stream_id, "INVALID_PAGE")

    def _reject(self, stream_id: str, code: QuarantineCode) -> None:
        _require_stream(stream_id)
        self._require_idle()
        with self._conn.transaction():
            through = self._locked_cursor(stream_id)
            self._quarantine(stream_id, through, code)

    def apply(self, stream_id: str, envelope: object) -> ApplyResult:
        _require_stream(stream_id)
        self._require_idle()
        with self._conn.transaction():
            through = self._locked_cursor(stream_id)
            if self.blocked(stream_id):
                return "blocked"
            try:
                entry = validate_entry(envelope)
                event: dict[str, Any] = entry["event"]
                if event["stream_id"] != stream_id:
                    raise ValueError("wrong stream")
            except ValueError:
                return self._quarantine(stream_id, through, "INVALID_ENVELOPE")
            key, seq, checksum = event["event_id"], entry["seq"], entry["digest"]
            body = self._conn.execute(
                "SELECT stream_id,seq,digest FROM learner.receipts WHERE event_id=%s",
                (key,),
            ).fetchone()
            if body is not None:
                if body == (stream_id, seq, checksum) and seq <= through:
                    return "duplicate"
                return self._quarantine(stream_id, through, "IDENTITY_CONFLICT")
            if seq <= through:
                return self._quarantine(stream_id, through, "IDENTITY_CONFLICT")
            if seq != through + 1:
                return "gap"
            outcome, kind = event["outcome_opaque_id"], event["event_type"]
            origin = self._conn.execute(
                """
                SELECT event_id,revision,tombstoned FROM learner.origins
                WHERE stream_id=%s AND outcome_id=%s
                """,
                (stream_id, outcome),
            ).fetchone()
            if kind == "verified_outcome":
                if origin is not None:
                    return self._quarantine(stream_id, through, "INVALID_LINEAGE")
            elif (
                origin is None
                or origin[2]
                or origin[0] != event["original_event_id"]
                or origin[1] + 1 != event["correction_revision"]
            ):
                return self._quarantine(stream_id, through, "INVALID_LINEAGE")

            # A concurrent stream can claim this ID between the check and insert.
            receipt = self._conn.execute(
                """
                INSERT INTO learner.receipts(stream_id,seq,event_id,digest,kind)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING event_id
                """,
                (stream_id, seq, key, checksum, kind),
            ).fetchone()
            if receipt is None:
                return self._quarantine(stream_id, through, "IDENTITY_CONFLICT")
            if kind == "verified_outcome":
                self._conn.execute(
                    "INSERT INTO learner.origins(stream_id,outcome_id,event_id) VALUES (%s,%s,%s)",
                    (stream_id, outcome, key),
                )
                self._conn.execute(
                    "INSERT INTO learner.contributions(origin_event_id,event) VALUES (%s,%s)",
                    (key, Jsonb(event)),
                )
            else:
                assert origin is not None
                self._update_contribution(origin[0], event)
            self._conn.execute(
                "UPDATE learner.cursors SET through_seq=%s WHERE stream_id=%s", (seq, stream_id)
            )
            if self._precommit:
                self._precommit()
            return "applied"

    def _update_contribution(self, original_id: str, event: dict[str, Any]) -> None:
        deleted = event["event_type"] == "tombstone"
        self._conn.execute(
            "UPDATE learner.origins SET revision=%s,tombstoned=%s WHERE event_id=%s",
            (event["correction_revision"], deleted, original_id),
        )
        if deleted:
            changed = self._conn.execute(
                "DELETE FROM learner.contributions WHERE origin_event_id=%s", (original_id,)
            )
        else:
            replacements = {
                key: event[key]
                for key in (
                    "label",
                    "verification_rule_version",
                    "test_passed",
                    "criteria_passed",
                    "security_passed",
                )
            }
            changed = self._conn.execute(
                "UPDATE learner.contributions SET event=event || %s WHERE origin_event_id=%s",
                (Jsonb(replacements), original_id),
            )
        if changed.rowcount != 1:
            raise RuntimeError("learner contribution state inconsistent")

    def ack_point(self, stream_id: str) -> tuple[int, str, str] | None:
        self._require_idle()
        row = self._conn.execute(
            """
            SELECT c.through_seq,r.event_id,r.digest FROM learner.cursors c
            JOIN learner.receipts r ON (r.stream_id,r.seq)=(c.stream_id,c.through_seq)
            WHERE c.stream_id=%s
            """,
            (stream_id,),
        ).fetchone()
        return (int(row[0]), str(row[1]), str(row[2])) if row else None

    def effective(self, stream_id: str) -> list[dict[str, Any]]:
        result = self._conn.execute(
            """
            SELECT c.event FROM learner.contributions c
            JOIN learner.origins o ON o.event_id=c.origin_event_id
            WHERE o.stream_id=%s AND NOT o.tombstoned ORDER BY o.event_id
            """,
            (stream_id,),
        )
        return [dict(row[0]) for row in result]

    def checksum(self, stream_id: str) -> str:
        _require_stream(stream_id)
        self._require_idle()
        with self._conn.transaction():
            self._conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            through = self.cursor(stream_id)
            receipts = self._conn.execute(
                """
                SELECT seq,event_id,digest,kind FROM learner.receipts
                WHERE stream_id=%s ORDER BY seq
                """,
                (stream_id,),
            ).fetchall()
            return digest(
                {
                    "stream_id": stream_id,
                    "cursor": through,
                    "events": receipts,
                    "effective": self.effective(stream_id),
                }
            )
