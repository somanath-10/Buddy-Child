"""Selective model publication/replay on separate, disposable learner databases."""

from datetime import timedelta
from hashlib import sha256

import psycopg
import pytest
from conftest import connect
from p09.test_ingestion import change, entry, root_event

from child_ai.snapshots import (
    load_active,
    observe_activation,
    publish_snapshot,
    rollback_snapshot,
    snapshot_generation,
)
from child_ai.store import Store
from common.experience import canonical
from common.strict_json import decode_json

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P10-T03")]


def test_p10_snapshot_replay_rollback_and_correction_fence(
    learner_database, restored_database, record_property
):
    dc = learner_database
    rebuilt = restored_database
    first = root_event(1)
    stream = first["stream_id"]
    second = {**root_event(2), "label": "failure", "test_passed": False}
    third = change(first, 3, 1, delete=True)
    other = root_event(1, stream="stream_" + "a" * 32, key="event_" + "a" * 32)
    with (
        connect(dc.learner, autocommit=True) as ingest,
        connect(dc.admin, autocommit=True) as writer,
        connect(dc.admin, autocommit=True) as reader,
        connect(rebuilt.learner, autocommit=True) as replay,
        connect(rebuilt.admin, autocommit=True) as rebuilt_writer,
    ):
        store, restored = Store(ingest), Store(replay)
        writer.execute("SET ROLE child_snapshot_writer")
        rebuilt_writer.execute("SET ROLE child_snapshot_writer")
        reader.execute("SET ROLE child_advice_reader")
        reader.execute("SET default_transaction_read_only=on")
        assert load_active(reader) is None
        assert store.apply(other["stream_id"], entry(other)) == "applied"
        assert store.apply(stream, entry(first)) == "applied"
        older = publish_snapshot(writer, [stream], expected_generation=0)
        assert older == load_active(reader, as_of=older.available_at)
        assert older.available_at >= older.data_as_of
        assert load_active(reader, as_of=older.available_at - timedelta(microseconds=1)) is None
        assert older.watermarks == ({"stream_id": stream, "seq": 1},)
        assert [(r.trials, r.successes, r.excluded) for r in older.rows] == [(1, 1, 0)]
        assert store.apply(stream, entry(second)) == "applied"
        newer = publish_snapshot(writer, [stream], expected_generation=1)
        assert newer.watermarks == ({"stream_id": stream, "seq": 2},)
        assert older.learner_version != newer.learner_version
        assert [(r.trials, r.successes, r.excluded) for r in newer.rows] == [(2, 1, 0)]
        assert load_active(reader) == newer
        with pytest.raises(psycopg.errors.CheckViolation, match="SNAPSHOT_GENERATION_CONFLICT"):
            rollback_snapshot(writer, older.learner_version, expected_generation=1)
        assert load_active(reader) == newer
        with writer.transaction():
            gen = writer.execute(
                "SELECT learner.activate_snapshot(%s,%s)", (older.learner_version, 2)
            ).fetchone()[0]
            # An uncommitted change is invisible; same-transaction attestation is denied.
            assert load_active(reader) == newer
            assert writer.execute(
                "SELECT learner.observe_snapshot(%s,%s)", (older.learner_version, gen)
            ).fetchone() == (False,)
        assert gen == 3
        assert load_active(reader) is None  # Commit alone is not the visibility receipt.
        rolled = observe_activation(writer, older.learner_version, gen)
        assert rolled == load_active(reader)
        assert rolled.available_at >= newer.available_at
        assert rolled.rows == older.rows and rolled.data_sha256 == older.data_sha256
        # Both historical versions are retained; activating the second again does not rewrite them.
        assert writer.execute("SELECT count(*) FROM learner.snapshot_versions").fetchone() == (2,)
        assert (
            rollback_snapshot(writer, newer.version, expected_generation=3).learner_version
            == newer.version
        )

        assert store.apply(stream, entry(third)) == "applied"
        assert load_active(reader) is None  # Never issue advice resurrecting a removed sample.
        with pytest.raises(psycopg.errors.CheckViolation, match="SNAPSHOT_UNSAFE"):
            rollback_snapshot(writer, older.version, expected_generation=4)
        assert snapshot_generation(writer) == 4
        final = publish_snapshot(writer, [stream], expected_generation=4)
        assert final.watermarks == ({"stream_id": stream, "seq": 3},)
        assert [(r.trials, r.successes, r.excluded) for r in final.rows] == [(1, 0, 0)]

        for event in (first, second, third):
            assert restored.apply(stream, entry(event)) == "applied"
        rebuilt_snapshot = publish_snapshot(rebuilt_writer, [stream], expected_generation=0)
        assert rebuilt_snapshot.learner_version == final.learner_version
        assert rebuilt_snapshot.data_sha256 == final.data_sha256
        assert rebuilt_snapshot.state_sha256 == final.state_sha256
        assert rebuilt_snapshot.watermarks == final.watermarks
        assert rebuilt_snapshot.rows == final.rows

        for forbidden in (
            "SELECT * FROM learner.receipts",
            "SELECT * FROM learner.contributions",
            "SELECT * FROM learner.snapshot_versions",
            "SELECT learner.activate_snapshot(NULL,5)",
            "SELECT learner.observe_snapshot(NULL,5)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                reader.execute(forbidden)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            ingest.execute("SELECT * FROM learner.read_snapshot()")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute("DELETE FROM learner.snapshot_versions")

    record_property("replayed_exact_watermark", 3)
    record_property("deterministic_model_and_state_hashes", True)
    record_property("publication_rejected_before_commit", True)
    record_property("post_commit_visibility_receipt", True)
    record_property("post_tombstone_prior_model_rejected", True)


def test_p10_corrupt_model_never_publishes(learner_database, record_property):
    dc = learner_database
    event = root_event(1)
    stream = event["stream_id"]
    with (
        connect(dc.learner, autocommit=True) as ingest,
        connect(dc.admin, autocommit=True) as writer,
        connect(dc.admin, autocommit=True) as reader,
    ):
        writer.execute("SET ROLE child_snapshot_writer")
        reader.execute("SET ROLE child_advice_reader")
        assert Store(ingest).apply(stream, entry(event)) == "applied"
        verified = publish_snapshot(writer, [stream], expected_generation=0)
        (original,) = writer.execute(
            "SELECT manifest FROM learner.snapshot_versions WHERE learner_version=%s",
            (verified.learner_version,),
        ).fetchone()
        forged = decode_json(original.encode())
        forged["statistics"][0]["successes"] = 2
        bad = canonical(forged)
        bad_hash = sha256(bad).hexdigest()
        bad_version = "beta_v1_" + bad_hash
        # Even bytes with an internally matching transport hash prove no valid model.
        writer.execute(
            """
            INSERT INTO learner.snapshot_versions(learner_version,manifest,manifest_digest,data_as_of)
            VALUES (%s,%s,%s,%s)
            """,
            (bad_version, bad.decode(), bad_hash, verified.data_as_of),
        )
        with pytest.raises(ValueError, match="SNAPSHOT_INVALID"):
            rollback_snapshot(writer, bad_version, expected_generation=1)
        assert snapshot_generation(writer) == 1
        assert load_active(reader) == verified
    record_property("corrupted_counts_rejected", True)
    record_property("prior_version_remained_active", True)
