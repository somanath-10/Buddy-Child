"""Private Verification review port; no HTTP or agent capability exposes it."""

from typing import Any

from psycopg import Connection

from common.experience import validate_entry
from common.strict_json import decode_json


def apply_review(
    conn: Connection[Any],
    original_event_id: str,
    revision: int,
    *,
    reason: str,
    evidence_digest: str,
    predicates: tuple[bool | None, bool | None, bool | None] = (None, None, None),
) -> dict[str, Any]:
    """Append a review with the restricted reviewer DB identity.

    The reviewed evidence digest stays in Verification. SQL derives the label
    from independently reviewed predicates and never trusts a caller label.
    """
    if (
        type(revision) is not int
        or len(predicates) != 3
        or any(type(value) is not bool and value is not None for value in predicates)
    ):
        raise ValueError("INVALID_REVIEW")
    with conn.transaction():
        row = conn.execute(
            "SELECT * FROM learning.review_outcome(%s,%s,%s,%s,%s,%s,%s)",
            (original_event_id, revision, reason, evidence_digest, *predicates),
        ).fetchone()
        if row is None:
            raise RuntimeError("MISSING_REVIEW_RECEIPT")
        seq, encoded, digest = row
        return validate_entry(
            {"seq": seq, "event": decode_json(encoded.encode()), "digest": digest}
        )
