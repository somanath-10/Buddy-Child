"""One-shot operator CLI, actual private learner PostgreSQL and synthetic reviewed releases."""

import os
import secrets
import subprocess
import sys
from uuid import uuid4

import pytest
from conftest import connect
from p09.test_ingestion import change, entry, root_event
from p09_support import isolated_learner_database
from p11.test_registry import release_fixture

from child_ai.migrate import upgrade
from child_ai.release_registry import review_candidate, submit_candidate
from child_ai.snapshots import snapshot_generation, stage_snapshot
from child_ai.store import Store
from common.strict_json import decode_json

pytestmark = [pytest.mark.integration, pytest.mark.gate("P11-T04")]


def test_freshness_cli_is_explicit_scoped_and_read_only(learner_postgres):
    first = root_event(1)
    stream = first["stream_id"]
    other = root_event(1, stream="stream_" + "a" * 32, key="event_" + "a" * 32)
    password = secrets.token_hex(32)
    with (
        isolated_learner_database(*learner_postgres, through=None) as db,
        connect(db.admin, autocommit=True) as admin,
        connect(db.learner, autocommit=True) as ingest,
    ):
        upgrade(admin, db.learner.password.get_secret_value(), snapshot_password=password)
        env = {
            "PATH": os.environ["PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
            "CHILD_DB_HOST": "127.0.0.1",
            "CHILD_DB_PORT": str(db.admin.port),
            "CHILD_DB_NAME": db.admin.name,
            "CHILD_SNAPSHOT_DB_PASSWORD": password,
            "CHILD_LEARNER_TRUST_LEVEL": "L0",
        }

        def cli(*ids, level="L0"):
            return subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "child_ai.shadow_freshness",
                    *(v for s in ids for v in ("--stream", s)),
                ],
                env={**env, "CHILD_LEARNER_TRUST_LEVEL": level},
                capture_output=True,
                timeout=15,
                check=False,
            )

        def inspect(*ids):
            proc = cli(*ids)
            assert proc.returncode == 0, proc.stderr
            assert password.encode() not in proc.stdout
            return decode_json(proc.stdout)

        def state():
            return tuple(
                admin.execute(f"SELECT count(*) FROM learner.{table}").fetchone()[0]
                for table in (
                    "cursors",
                    "receipts",
                    "snapshot_versions",
                    "shadow_candidates",
                    "shadow_reviews",
                )
            ), snapshot_generation(admin)

        empty = state()
        assert cli().returncode != 0
        for ids in ([stream, stream], ["*"], ["stream_" + f"{i:032x}" for i in range(101)]):
            refused = cli(*ids)
            assert refused.returncode != 0
            assert refused.stderr.strip().endswith(b": INVALID_FRESHNESS_SCOPE")
        assert cli(stream, level="L1").returncode != 0
        missing = inspect(stream)
        assert missing["status"] == "unknown_stream"
        assert missing["learner_cursors"] == [{"stream_id": stream, "seq": None}]
        assert state() == empty

        store = Store(ingest)
        assert store.apply(stream, entry(first)) == "applied"
        assert store.apply(other["stream_id"], entry(other)) == "applied"
        admin.execute("SET ROLE child_snapshot_writer")
        version = stage_snapshot(admin, [stream])
        dataset, checksum = release_fixture(stream)
        candidate = submit_candidate(admin, version, dataset_bytes=dataset, dataset_sha256=checksum)
        admin.execute("RESET ROLE")
        before = state()
        assert inspect(stream)["status"] == "no_visible_reviewed_snapshot"
        assert state() == before
        admin.execute("SET ROLE child_release_reviewer")
        active = review_candidate(
            admin,
            candidate.candidate_id,
            expected_digest=candidate.evidence_digest,
            approval_id=uuid4(),
            expected_generation=0,
            operation="approve",
        )
        assert active is not None
        admin.execute("RESET ROLE")
        before = state()
        assert stream not in str(inspect(other["stream_id"]))
        assert inspect(other["stream_id"])["status"] == "scope_mismatch"
        report = inspect(stream)
        assert report["status"] == "current_at_local_cursors" and report["generation"] == 1
        assert report["upstream_delivery_checked"] is report["quarantine_checked"] is False
        assert admin.execute(
            "SELECT has_table_privilege('child_snapshot_writer','learner.quarantine','SELECT')"
        ).fetchone() == (False,)
        assert report["candidate_id"] == candidate.candidate_id
        assert report["evidence_sha256"] == candidate.evidence_digest
        assert report["learner_version"] == version
        assert report["data_sha256"] == active.data_sha256
        assert report["state_sha256"] == active.state_sha256
        assert report["snapshot_watermarks"] == list(active.watermarks)
        assert report["events_behind"] == {stream: 0}
        assert state() == before
        assert store.apply(stream, entry(root_event(2))) == "applied"
        before = state()
        behind = inspect(stream)
        assert behind["status"] == "behind" and behind["events_behind"] == {stream: 1}
        assert state() == before
        # An older synthetic cut does not become current just because the model still exists.
        admin.execute("UPDATE learner.snapshot_versions SET data_as_of=now()-interval '2 days'")
        assert inspect(stream)["status"] == "expired"
        assert store.apply(stream, entry(change(first, 3, 1, delete=True))) == "applied"
        before = state()
        blocked = inspect(stream)
        assert blocked["status"] == "no_visible_reviewed_snapshot"
        assert "learner_version" not in blocked and "candidate_id" not in blocked
        assert state() == before


@pytest.mark.unit
def test_freshness_failure_reasons_are_fixed_codes_without_values():
    import psycopg

    from child_ai.shadow_freshness import failure_reason

    assert failure_reason(ValueError("SNAPSHOT_AHEAD_OF_LOCAL_CURSOR")) == (
        "SNAPSHOT_AHEAD_OF_LOCAL_CURSOR"
    )
    assert failure_reason(ValueError("invalid literal for int(): 'private'")) == (
        "INVALID_CONFIGURATION"
    )
    timeout = psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
    assert failure_reason(timeout) == "DATABASE_ERROR_57014"
    assert failure_reason(psycopg.OperationalError("password for user x")) == (
        "DATABASE_UNAVAILABLE"
    )
    assert failure_reason(OSError("/private/path")) == "INVALID_CONFIGURATION"
