"""A good dataset may only release the exact model it rebuilds, by separate review."""

import json
import sys
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from conftest import ROOT, connect
from p09.test_ingestion import entry, root_event
from p11.test_registry import _review, _submit, release_fixture
from p11.test_registry import release_database as release_database  # noqa: PLC0414

from child_ai import review_release
from child_ai.snapshots import load_active, snapshot_generation, stage_snapshot
from child_ai.store import Store

sys.path.insert(0, str(ROOT / "scripts"))


@pytest.mark.integration
@pytest.mark.security
@pytest.mark.gate("P11-T04")
@pytest.mark.parametrize("fault", ["label", "watermark"])
def test_dataset_that_does_not_rebuild_the_model_is_refused(release_database, fault):
    db = release_database
    first = root_event(1)
    stream = first["stream_id"]
    if fault == "label":
        # The learner saw a failure where the evaluated data records a success.
        first.update(label="failure", test_passed=False)
    dataset = release_fixture(stream)
    with (
        connect(db.learner, autocommit=True) as ingest,
        connect(db.admin, autocommit=True) as writer,
        connect(db.admin, autocommit=True) as reviewer,
    ):
        store = Store(ingest)
        last = 97 if fault == "watermark" else 1  # One more event than the dataset holds.
        for seq in range(1, last + 1):
            assert store.apply(stream, entry(first if seq == 1 else root_event(seq))) == "applied"
        writer.execute("SET ROLE child_snapshot_writer")
        reviewer.execute("SET ROLE child_release_reviewer")
        candidate = _submit(writer, stage_snapshot(writer, [stream]), dataset)
        assert (candidate.status, candidate.gate_reason) == ("REJECTED", "snapshot_mismatch")
        for operation in ("approve", "rollback"):
            with pytest.raises(psycopg.errors.CheckViolation, match="RELEASE_BLOCKED"):
                _review(reviewer, candidate, 0, operation=operation)
        assert snapshot_generation(writer) == 0
        # The database refuses the same evidence even if the client calls it clear.
        evidence = reviewer.execute(
            "SELECT evidence::text FROM learner.shadow_candidates"
        ).fetchone()[0]
        assert json.loads(evidence)["gate_reason"] == "snapshot_mismatch"
        with (
            connect(db.admin) as admin,
            pytest.raises(psycopg.errors.CheckViolation, match="RELEASE_EVIDENCE_MISMATCH"),
        ):
            admin.execute(
                """
                INSERT INTO learner.shadow_candidates
                SELECT (jsonb_populate_record(c,jsonb_build_object('gate_reason','clear',
                    'evidence',replace(c.evidence::text,'"snapshot_mismatch"','"clear"')))).*
                FROM learner.shadow_candidates c
                """
            )


@pytest.mark.integration
@pytest.mark.security
@pytest.mark.gate("P11-T04")
def test_review_command_is_dry_until_applied(release_database, monkeypatch, capsys):
    db = release_database
    first = root_event(1)
    with (
        connect(db.learner, autocommit=True) as ingest,
        connect(db.admin, autocommit=True) as writer,
        connect(db.admin, autocommit=True) as reader,
    ):
        assert Store(ingest).apply(first["stream_id"], entry(first)) == "applied"
        writer.execute("SET ROLE child_snapshot_writer")
        reader.execute("SET ROLE child_advice_reader")
        version = stage_snapshot(writer, [first["stream_id"]])
        candidate = _submit(writer, version, release_fixture(first["stream_id"]))

        def dedicated(**_settings):
            conn = connect(db.admin, autocommit=True)
            conn.execute("SET ROLE child_release_reviewer")
            return conn

        monkeypatch.setattr(review_release, "database_parameters", dict)
        monkeypatch.setattr(review_release, "required_secret", lambda _name: "unused")
        monkeypatch.setattr(review_release, "psycopg", SimpleNamespace(connect=dedicated))
        argv = [
            "review_release",
            candidate.candidate_id,
            "--evidence-digest",
            candidate.evidence_digest,
            "--operation",
            "approve",
            "--approval-id",
            str(uuid4()),
            "--expected-generation",
            "0",
        ]
        monkeypatch.setattr(sys, "argv", argv)
        review_release.main()
        assert "DRY RUN, nothing changed" in capsys.readouterr().out
        assert load_active(reader) is None
        monkeypatch.setattr(sys, "argv", [*argv, "--apply"])
        review_release.main()
        assert "status=SHADOW_ACTIVE generation=1" in capsys.readouterr().out
        assert load_active(reader).learner_version == version
        argv[3] = "0" * 64
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(ValueError, match="RELEASE_EVIDENCE_MISMATCH"):
            review_release.main()


@pytest.mark.unit
@pytest.mark.gate("P11-T02")
def test_reviewed_policy_file_must_equal_the_installed_thresholds(tmp_path):
    import run_evaluation

    run_evaluation.check_policy()
    policy = json.loads(run_evaluation.CONFIG.read_text())
    policy["release_policy"]["min_matched"] = 1
    looser = tmp_path / "policy.json"
    looser.write_text(json.dumps(policy))
    with pytest.raises(ValueError, match="EVALUATION_POLICY_MISMATCH"):
        run_evaluation.check_policy(looser)
