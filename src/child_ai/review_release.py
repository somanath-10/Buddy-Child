"""Explicit human review of one staged L0 candidate. Dry unless --apply is given."""

import argparse
from typing import Any, get_args
from uuid import UUID

import psycopg

from child_ai.release_registry import Review, review_candidate
from child_ai.settings import database_parameters, require_learner_l0, required_secret
from child_ai.snapshots import snapshot_generation

ROLE = "child_release_reviewer"


def describe(conn: psycopg.Connection[Any], candidate_id: str, expected_digest: str) -> str:
    row = conn.execute(
        """
        SELECT learner_version,gate_reason,status FROM learner.shadow_candidates
        WHERE candidate_id=%s AND evidence_digest=%s
        """,
        (candidate_id, expected_digest),
    ).fetchone()
    if row is None:
        raise ValueError("RELEASE_EVIDENCE_MISMATCH")
    return (
        f"learner_version={row[0]} gate_reason={row[1]} status={row[2]} "
        f"generation={snapshot_generation(conn)}"
    )


def main() -> None:
    require_learner_l0()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate_id")
    parser.add_argument("--evidence-digest", required=True)
    parser.add_argument("--operation", choices=get_args(Review.__value__), required=True)
    parser.add_argument("--approval-id", type=UUID, required=True)
    parser.add_argument("--expected-generation", type=int, required=True)
    parser.add_argument("--apply", action="store_true", help="act; otherwise only show it")
    args = parser.parse_args()
    with psycopg.connect(
        **database_parameters(),
        user=ROLE,
        password=required_secret("CHILD_REVIEWER_DB_PASSWORD"),
        autocommit=True,
    ) as conn:
        state = describe(conn, args.candidate_id, args.evidence_digest)
        if not args.apply:
            print(f"DRY RUN, nothing changed: {state}")
            return
        review_candidate(
            conn,
            args.candidate_id,
            expected_digest=args.evidence_digest,
            approval_id=args.approval_id,
            expected_generation=args.expected_generation,
            operation=args.operation,
        )
        print(
            f"{args.operation} recorded: {describe(conn, args.candidate_id, args.evidence_digest)}"
        )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, psycopg.Error):
        raise SystemExit("learner release review failed; nothing was recorded") from None
