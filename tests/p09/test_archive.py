"""Reviewed outcomes and immutable archive recovery across isolated local databases."""

from dataclasses import replace
from hashlib import sha256
from os import urandom
from uuid import uuid4

import psycopg
import pytest
from conftest import connect
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p09_support import FEED_PATH, ack_for, create_events, feed_process, rows
from pydantic import SecretBytes

from buddy.learning_boundary.archive import checkpoint, open_archive, restore_receipt
from buddy.verification.corrections import apply_review
from child_ai.ingestion.pull_worker import PullWorker
from child_ai.store import Store
from common.experience import canonical, digest
from common.strict_json import decode_json

pytestmark = [pytest.mark.integration, pytest.mark.security]


def _pull(client, stream, *, after=0):
    status, raw = client.request("GET", f"{FEED_PATH}/{stream}/events?after_seq={after}&limit=50")
    assert status == 200
    return decode_json(raw)["events"]


def _review(conn, entry, rev, reason="verified_regression", predicates=(False, True, True)):
    return apply_review(
        conn,
        entry["event"]["event_id"],
        rev,
        reason=reason,
        evidence_digest="a" * 64,
        predicates=predicates,
    )


@pytest.mark.gate("P09-T05")
@pytest.mark.gate("P09-T11")
def test_review_authority_revision_and_tombstone(
    learning_database, learner_database, restored_database, encrypted_blobs, record_property
):
    db = learning_database
    create_events(db, encrypted_blobs)
    with feed_process(db) as client:
        first, second = _pull(client, db.stream)
        assert first["event"]["label"] == second["event"]["label"] == "success"
        for setting in (db.feed, db.worker):
            with connect(setting) as wrong, pytest.raises(psycopg.errors.InsufficientPrivilege):
                _review(wrong, first, 1)

        with connect(db.admin, autocommit=True) as conn:
            conn.execute("SET ROLE buddy_learning_reviewer")
            with pytest.raises(psycopg.errors.CheckViolation, match="ORIGINAL_REQUIRED"):
                _review(
                    conn,
                    {"event": {"event_id": f"event_{uuid4().hex}"}},
                    1,
                )
            with pytest.raises(psycopg.errors.CheckViolation, match="REVIEW_REVISION"):
                _review(conn, first, 2)
            with pytest.raises(psycopg.errors.CheckViolation, match="INVALID_REVIEW"):
                _review(conn, first, 1, "owner_feedback", (True, True, True))
            correction = _review(conn, first, 1)
            assert _review(conn, first, 1) == correction
            with pytest.raises(psycopg.errors.CheckViolation, match="REVIEW_CONFLICT"):
                _review(conn, first, 1, "label_error", (True, True, True))
            tombstone = _review(conn, first, 2, "authorized_deletion", (None, None, None))
            assert _review(conn, first, 1) == correction
            with pytest.raises(psycopg.errors.CheckViolation, match="OUTCOME_REMOVED"):
                _review(conn, first, 3, "label_error", (True, True, True))
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("UPDATE learning.experience_streams SET retention_floor=1")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("UPDATE verification.outcome_reviews SET reason='owner_feedback'")
        assert [correction, tombstone] == _pull(client, db.stream, after=2)
        assert rows(
            db,
            """
            SELECT r.correction_revision,r.reason,o.event_type
            FROM verification.outcome_reviews r JOIN learning.experience_outbox o USING(event_id)
            ORDER BY r.correction_revision
            """,
        ) == [(1, "verified_regression", "correction"), (2, "authorized_deletion", "tombstone")]
        assert "evidence_digest" not in str(correction)

        with connect(learner_database.learner, autocommit=True) as primary:
            store = Store(primary)
            assert store.apply(db.stream, correction) == "gap"
            assert store.cursor(db.stream) == 0
            for entry in (first, second, correction):
                assert store.apply(db.stream, entry) == "applied"
            assert store.apply(db.stream, correction) == "duplicate"
            assert sorted(e["label"] for e in store.effective(db.stream)) == ["failure", "success"]
            assert store.apply(db.stream, tombstone) == "applied"
            assert store.apply(db.stream, tombstone) == "duplicate"
            assert store.effective(db.stream) == [second["event"]]
            expected = store.checksum(db.stream)
            # A conflicting, otherwise valid reuse of a committed ID blocks without mutation.
            altered = {**first["event"], "duration_ms": (first["event"]["duration_ms"] + 1) % 1000}
            collision = {**first, "event": altered, "digest": digest(altered)}
            assert store.apply(db.stream, collision) == "quarantined"
            assert store.blocked(db.stream) and store.cursor(db.stream) == 4
            assert store.checksum(db.stream) == expected
            assert store.apply(db.stream, tombstone) == "blocked"

        with connect(restored_database.learner, autocommit=True) as restored:
            replay = Store(restored)
            for entry in _pull(client, db.stream):
                assert replay.apply(db.stream, entry) == "applied"
            assert replay.cursor(db.stream) == 4 and replay.checksum(db.stream) == expected
            assert replay.effective(db.stream) == [second["event"]]
            assert not replay.blocked(db.stream)
    record_property("review_revision_gap_rejected", True)
    record_property("original_learner_quarantined", True)
    record_property("recovered_cursor", 4)
    record_property("checkpointless_replay_equal", True)


@pytest.mark.gate("P09-T12")
def test_authenticated_encrypted_checkpoint_and_tail_replay(
    learning_database,
    learner_database,
    restored_database,
    encrypted_blobs,
    tmp_path,
    record_property,
):
    db = learning_database
    create_events(db, encrypted_blobs)
    key = SecretBytes(urandom(32))
    path = tmp_path / "reviewed.checkpoint"
    approval = uuid4()
    with (
        feed_process(db) as client,
        connect(db.admin, autocommit=True) as operator,
        connect(learner_database.learner, autocommit=True) as original,
        connect(restored_database.learner, autocommit=True) as restored,
    ):
        first, second = _pull(client, db.stream)
        store = Store(original)
        poller = PullWorker(store, client, limit=2)
        operator.execute("SET ROLE buddy_learning_archive")
        with pytest.raises(psycopg.errors.CheckViolation, match="CHECKPOINT_REQUIRES_ACK"):
            checkpoint(operator, db.stream, 2, key=key, path=path, approval_id=approval)
        assert not path.exists()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _review(operator, first, 1)
        assert poller.poll() == 2
        assert store.cursor(db.stream) == 2

        # Wrong prefix bytes never advance floor even with a narrow operator role.
        with pytest.raises(psycopg.errors.CheckViolation, match="CHECKPOINT_PREFIX_MISMATCH"):
            operator.execute(
                "SELECT learning.commit_checkpoint(%s,%s,%s,%s,%s)",
                (db.stream, 2, "0" * 64, "1" * 64, approval),
            )
        assert rows(db, "SELECT retention_floor FROM learning.experience_streams") == [(0,)]
        receipt = checkpoint(operator, db.stream, 2, key=key, path=path, approval_id=approval)
        assert receipt == checkpoint(
            operator, db.stream, 2, key=key, path=path, approval_id=approval
        )
        assert receipt == restore_receipt(operator, db.stream, 2)
        assert first["event"]["event_id"].encode() not in path.read_bytes()
        assert first["event"]["outcome_opaque_id"].encode() not in path.read_bytes()
        with pytest.raises(ValueError, match="INVALID_ARCHIVE_AUTHENTICATION"):
            open_archive(receipt, key=SecretBytes(urandom(32)), path=path)
        with pytest.raises(ValueError, match="INVALID_ARCHIVE_AUTHENTICATION"):
            open_archive(replace(receipt, approval_id=uuid4()), key=key, path=path)
        corrupted = tmp_path / "corrupt.checkpoint"
        ciphertext = path.read_bytes()
        bad_bytes = ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])
        corrupted.touch(mode=0o600)
        corrupted.write_bytes(bad_bytes)
        with pytest.raises(ValueError, match="ARCHIVE_BLOB_MISMATCH"):
            open_archive(receipt, key=key, path=corrupted)
        with pytest.raises(ValueError, match="INVALID_ARCHIVE_AUTHENTICATION"):
            open_archive(
                replace(receipt, blob_digest=sha256(bad_bytes).hexdigest()), key=key, path=corrupted
            )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            operator.execute("DELETE FROM learning.archive_checkpoints")
        with connect(db.feed) as feed, pytest.raises(psycopg.errors.InsufficientPrivilege):
            restore_receipt(feed, db.stream, 2)

        operator.execute("SET ROLE buddy_learning_reviewer")
        correction = _review(operator, first, 1)
        tombstone = _review(operator, first, 2, "retention", (None, None, None))
        assert poller.poll() == 2
        assert store.cursor(db.stream) == 4 and store.effective(db.stream) == [second["event"]]
        assert rows(db, "SELECT through_seq FROM learning.feed_delivery_offsets") == [(4,)]

        assert client.request("GET", f"{FEED_PATH}/{db.stream}/events?after_seq=1&limit=2") == (
            409,
            b'{"error":"CHECKPOINT_REQUIRED"}',
        )
        replay = Store(restored)
        replay_poller = PullWorker(replay, client, limit=1)
        assert replay_poller.poll() == 0 and db.stream in replay_poller.checkpoint_required
        assert replay.cursor(db.stream) == 0
        assert (
            client.request("POST", f"{FEED_PATH}/{db.stream}/ack", canonical(ack_for(second)))[0]
            == 409
        )  # A restored learner cannot regress the Buddy delivery offset.

        # Offline readback of the approved archive, then ordinary authenticated tail pulls.
        archived = open_archive(receipt, key=key, path=path)
        assert archived == (first, second)
        for entry in archived:
            assert replay.apply(db.stream, entry) == "applied"

        def poll_one():
            # A full stream-index page may have one empty continuation.
            return replay_poller.poll() or replay_poller.poll()

        assert poll_one() == 1
        assert replay.cursor(db.stream) == 3
        assert rows(db, "SELECT through_seq FROM learning.feed_delivery_offsets") == [(4,)]
        assert poll_one() == 1 and replay.cursor(db.stream) == 4
        assert replay.ack_point(db.stream) == (
            4,
            tombstone["event"]["event_id"],
            tombstone["digest"],
        )
        assert correction["seq"] == 3
        assert replay.checksum(db.stream) == store.checksum(db.stream)
        assert replay.effective(db.stream) == store.effective(db.stream)
        assert rows(db, "SELECT count(*) FROM learning.experience_outbox") == [(4,)]

    record_property("reviewed_archive_through", 2)
    record_property("replayed_tail_through", 4)
    record_property("buddy_ack_preserved", 4)
    record_property("restored_state_digest_matches", True)
    record_property("tampered_archive_rejected", True)
