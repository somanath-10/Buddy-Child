"""Isolated synthetic release registry; older P10 snapshots require fresh review."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from conftest import connect
from p09.test_ingestion import change, entry, root_event
from p09_support import isolated_learner_database

from child_ai.evaluation.dataset import freeze_dataset
from child_ai.migrate import upgrade
from child_ai.release_registry import review_candidate, submit_candidate
from child_ai.snapshots import load_active, publish_snapshot, snapshot_generation, stage_snapshot
from child_ai.store import Store
from common.strict_json import decode_json

pytestmark = [pytest.mark.integration, pytest.mark.security]


@pytest.fixture
def release_database(learner_postgres):
    with isolated_learner_database(*learner_postgres, through=None) as db:
        yield db


def release_fixture(stream, *, holdout=16, week_shift=False):
    """Separate calibrated toy data for exercising fixture admission and refusal."""
    start = datetime(2026, 5, 1, tzinfo=UTC)
    length = 64 + 16 + holdout

    def time(offset):
        return (start + timedelta(seconds=offset)).isoformat().replace("+00:00", "Z")

    rows = []
    verdicts = []
    for index in range(1, length + 1):
        key = f"observation_{index:032x}"
        task = "backend_optimization" if week_shift and index > 80 else "regression_test"
        rows.append(
            {
                "observation_id": key,
                "group_id": f"group_{index:032x}",
                "decision_at": time(2 * index),
                "decision_watermark": index - 1,
                "task_type": task,
                "environment": "synthetic",
                "complexity": "low",
                "agent_major_version": 1,
                "strategy_catalog_version": 1,
                "selector_version": 1,
                "verification_rule_version": 1,
                "strategy_id": "test_first",
                "strategy_version": 1,
                "latency_ms": 10,
                "cost_microunits": 50,
            }
        )
        verdicts.append(
            {
                "observation_id": key,
                "revision": 0,
                "seq": index,
                "committed_at": time(2 * index + 1),
                "label": "success",
                "test_passed": True,
                "criteria_passed": True,
                "security_passed": True,
                "verification_rule_version": 1,
            }
        )
    return freeze_dataset(
        {
            "schema_version": 1,
            "dataset_id": f"dataset_{1:032x}",
            "dataset_revision": 1,
            "parent_manifest_sha256": None,
            "seed": 11,
            "provenance": "deterministic_synthetic_fixture",
            "scope": "offline_synthetic_L0",
            "stream_id": stream,
            "train_before": time(129),
            "validation_before": time(161),
            "frozen_at": time(2 * length + 3),
            "rows": rows,
            "verdicts": verdicts,
        }
    )


def _submit(writer, version, dataset):
    raw, checksum = dataset
    return submit_candidate(writer, version, dataset_bytes=raw, dataset_sha256=checksum)


def _review(reviewer, candidate, generation, *, operation="approve", approval=None):
    return review_candidate(
        reviewer,
        candidate.candidate_id,
        expected_digest=candidate.evidence_digest,
        approval_id=approval or uuid4(),
        expected_generation=generation,
        operation=operation,
    )


@pytest.mark.gate("P11-T04")
def test_p11_bad_candidate_cannot_displace_reviewed_release_and_rollback(
    learner_database, record_property
):
    db = learner_database
    first = root_event(1)
    stream = first["stream_id"]
    fixture = release_fixture(stream)
    with (
        connect(db.learner, autocommit=True) as ingest,
        connect(db.admin, autocommit=True) as writer,
        connect(db.admin, autocommit=True) as reader,
        connect(db.admin, autocommit=True) as reviewer,
    ):
        store = Store(ingest)
        writer.execute("SET ROLE child_snapshot_writer")
        reader.execute("SET ROLE child_advice_reader")
        assert store.apply(stream, entry(first)) == "applied"
        legacy = publish_snapshot(writer, [stream], expected_generation=0)
        assert load_active(reader) == legacy
        with connect(db.admin, autocommit=True) as migrator:
            upgrade(migrator, db.learner.password.get_secret_value())
        reviewer.execute("SET ROLE child_release_reviewer")
        assert load_active(reader) is None
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute("SELECT learner.activate_snapshot(%s,1)", (legacy.learner_version,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute("SELECT learner.observe_snapshot(%s,1)", (legacy.learner_version,))
        assert writer.execute("SELECT count(*) FROM learner.snapshot_versions").fetchone() == (1,)
        pending = _submit(writer, legacy.learner_version, fixture)
        assert (pending.status, pending.gate_reason) == ("CANDIDATE", "clear")
        assert _submit(writer, legacy.learner_version, fixture) == pending
        assert load_active(reader) is None
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _review(writer, pending, 1)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reviewer.execute("UPDATE learner.shadow_candidates SET gate_reason='clear'")
        with pytest.raises(ValueError, match="RELEASE_REVIEW_REQUIRED"):
            review_candidate(
                reviewer,
                pending.candidate_id,
                expected_digest="0" * 64,
                approval_id=uuid4(),
                expected_generation=1,
            )
        receipt = uuid4()
        prior = _review(reviewer, pending, 1, approval=receipt)
        assert prior is not None and prior == load_active(reader)
        assert _review(reviewer, pending, 1, approval=receipt) == prior
        assert snapshot_generation(writer) == 2 and prior.available_at >= legacy.available_at
        with pytest.raises(psycopg.errors.CheckViolation, match="RELEASE_REVIEW_CONFLICT"):
            _review(reviewer, pending, 2, operation="rollback", approval=receipt)

        assert store.apply(stream, entry(root_event(2))) == "applied"
        staged = stage_snapshot(writer, [stream])
        assert staged != prior.learner_version
        weak = _submit(writer, staged, release_fixture(stream, holdout=2))
        assert (weak.status, weak.gate_reason) == ("REJECTED", "weak_evidence")
        with pytest.raises(psycopg.errors.CheckViolation, match="RELEASE_BLOCKED"):
            _review(reviewer, weak, 2)
        assert snapshot_generation(writer) == 2 and load_active(reader) == prior
        outcome_checkpoint = store.checksum(stream)
        next_candidate = _submit(writer, staged, fixture)
        newer = _review(reviewer, next_candidate, 2)
        assert newer is not None and newer.learner_version == staged
        assert snapshot_generation(writer) == 3 and load_active(reader) == newer
        rolled = _review(reviewer, pending, 3, operation="rollback")
        assert rolled is not None and rolled.learner_version == prior.learner_version
        assert rolled.available_at >= newer.available_at and snapshot_generation(writer) == 4
        assert store.checksum(stream) == outcome_checkpoint and store.cursor(stream) == 2
        assert store.apply(stream, entry(change(first, 3, 1, delete=True))) == "applied"
        assert load_active(reader) is None
        with pytest.raises(psycopg.errors.CheckViolation, match="SNAPSHOT_UNSAFE"):
            _review(reviewer, next_candidate, 4, operation="rollback")
        assert snapshot_generation(writer) == 4
    record_property("unreviewed_legacy_pointer_hidden", True)
    record_property("weak_candidate_rejected_without_pointer_mutation", True)
    record_property("reviewed_shadow_rollback_preserved_ingestion_checksum", True)
    record_property("rollback_cannot_resurrect_tombstoned_trial", True)


@pytest.mark.gate("P11-T09")
def test_p11_rejects_incompatible_strategy_and_unlinked_parent(release_database, record_property):
    db = release_database
    sample = root_event(1)
    stream = sample["stream_id"]
    with (
        connect(db.learner, autocommit=True) as ingest,
        connect(db.admin, autocommit=True) as writer,
        connect(db.admin, autocommit=True) as reader,
        connect(db.admin, autocommit=True) as reviewer,
    ):
        writer.execute("SET ROLE child_snapshot_writer")
        reader.execute("SET ROLE child_advice_reader")
        reviewer.execute("SET ROLE child_release_reviewer")
        store = Store(ingest)
        assert store.apply(stream, entry(sample)) == "applied"
        fixture = release_fixture(stream)
        original = _submit(writer, stage_snapshot(writer, [stream]), fixture)
        valid = _review(reviewer, original, 0)
        assert valid is not None and valid == load_active(reader)
        assert store.apply(stream, entry({**root_event(2), "strategy_version": 4})) == "applied"
        mismatch = _submit(writer, stage_snapshot(writer, [stream]), fixture)
        assert (mismatch.status, mismatch.gate_reason) == ("REJECTED", "incompatible_version")
        with pytest.raises(psycopg.errors.CheckViolation, match="RELEASE_BLOCKED"):
            _review(reviewer, mismatch, 1)

        raw, checksum = fixture
        manifest = decode_json(raw)
        manifest["dataset_revision"] = 2
        manifest["parent_manifest_sha256"] = checksum
        child, child_sha = freeze_dataset(manifest)
        with pytest.raises(ValueError, match="RELEASE_REQUIRES_DATASET_PARENT"):
            submit_candidate(
                writer,
                original.learner_version,
                dataset_bytes=child,
                dataset_sha256=child_sha,
                parent_dataset=raw,
                parent_sha256="0" * 64,
            )
        assert valid == load_active(reader) and snapshot_generation(writer) == 1
        assert reviewer.execute("SELECT count(*) FROM learner.shadow_reviews").fetchone() == (1,)
    record_property("incompatible_strategy_rejected", True)
    record_property("parent_sha_independently_required", True)
    record_property("retains_prior_validated_snapshot", True)
