"""Audited operator actions over the learning feed, with a dry run by default."""

import secrets
from uuid import uuid4

import psycopg
import pytest
from conftest import connect
from fastapi.testclient import TestClient
from p09.test_failure_evidence import FailingSandbox, drive
from p09.test_failure_evidence import database as database  # noqa: PLC0414
from p09_support import CONSUMER, FEED_PATH, ack_for, rows
from psycopg import sql
from pydantic import SecretStr

from buddy.learning_boundary import operate, outbox
from buddy.learning_boundary.service import create_app
from common.experience import validate_page

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P09-T09")]


def act(db, role, *argv):
    with connect(db.admin, autocommit=True) as conn:
        conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
        return operate.run(conn, operate.parser().parse_args([str(value) for value in argv]))


def stream_of(db):
    [(stream,)] = rows(db, "SELECT stream_id FROM learning.experience_streams")
    return stream


def enroll(db, stream, *extra):
    return act(
        db,
        "buddy_learning_operator",
        "enroll",
        "--stream",
        stream,
        "--approval-id",
        uuid4(),
        *extra,
    )


def test_enrollment_is_dry_by_default_audited_and_serves_a_real_failure(database):
    db = database
    drive(db, FailingSandbox())
    stream = stream_of(db)
    offsets = "SELECT count(*) FROM learning.feed_delivery_offsets"
    audit = "SELECT action,stream_id,event_id FROM learning.operator_actions"
    assert enroll(db, stream).startswith("DRY RUN, nothing changed: enrolled")
    assert rows(db, offsets) == [(0,)] and rows(db, audit) == []
    listed = act(db, "buddy_learning_operator", "streams", "--project-id", db.project_a)
    assert "enrolled=false" in listed and str(db.project_a) not in listed
    assert enroll(db, stream, "--apply") == "enrolled"
    assert enroll(db, stream, "--apply") == "already enrolled; nothing changed"
    assert rows(db, audit) == [("enroll_stream", stream, None)]
    with pytest.raises(psycopg.errors.CheckViolation, match="STREAM_NOT_FOUND"):
        enroll(db, "stream_" + "0" * 32, "--apply")

    password, token = secrets.token_hex(32), secrets.token_hex(32)
    with connect(db.admin) as conn:
        conn.execute(
            sql.SQL("ALTER ROLE buddy_learning_feed LOGIN PASSWORD {}").format(
                sql.Literal(password)
            )
        )
    settings = db.admin.model_copy(
        update={"user": "buddy_learning_feed", "password": SecretStr(password)}
    )
    path, auth = f"{FEED_PATH}/{stream}/events", {"Authorization": f"Bearer {token}"}
    signing_key = secrets.token_hex(32)
    with TestClient(
        create_app(settings, token=token, signing_key=signing_key, consumer=CONSUMER)
    ) as api:
        page = api.get(path, params={"after_seq": 0}, headers=auth)
        events = validate_page(page.json())["events"]
        failures = [e["event"] for e in events if e["event"]["label"] == "failure"]
        assert len(failures) == 1
        # An unrun criterion is unknown, never reported as failed or passed.
        assert (failures[0]["test_passed"], failures[0]["criteria_passed"]) == (False, None)
        last = ack_for(events[-1])
        cursor = {
            "after_seq": last["through_seq"],
            "last_event_id": last["last_event_id"],
            "last_event_digest": last["last_event_digest"],
        }
        assert api.get(path, params=cursor, headers=auth).status_code == 200
        for changed in ({"last_event_digest": "0" * 64}, {"last_event_id": "event_" + "0" * 32}):
            refused = api.get(path, params={**cursor, **changed}, headers=auth)
            assert (refused.status_code, refused.json()["error"]) == (409, "LINEAGE_MISMATCH")
        for invalid in (
            {**cursor, "after_seq": 0},
            {**cursor, "last_event_digest": "x"},
            {"after_seq": last["through_seq"], "last_event_id": last["last_event_id"]},
        ):
            assert api.get(path, params=invalid, headers=auth).status_code == 400


def test_held_event_is_reprojected_not_edited(database, monkeypatch):
    db = database

    def held(_candidate):
        raise ValueError("synthetic scrubber fault")

    with monkeypatch.context() as patch:
        patch.setattr(outbox, "scrub_outcome", held)
        drive(db, FailingSandbox())
    stream = stream_of(db)
    [(event,)] = rows(
        db,
        """SELECT r.event_id FROM learning.requests r JOIN verification.verified_outcomes o
           ON o.outcome_id=r.outcome_id WHERE r.status='QUARANTINED' AND o.label='failure'""",
    )
    listed = act(db, "buddy_learning_operator", "quarantined", "--stream", stream)
    assert event in listed

    def retry(*extra):
        return act(
            db,
            "buddy_learning_operator",
            "retry-quarantined",
            "--event",
            event,
            "--approval-id",
            uuid4(),
            *extra,
        )

    with monkeypatch.context() as patch:
        patch.setattr(operate, "scrub_outcome", held)
        with pytest.raises(ValueError, match="scrubber fault"):
            retry("--apply")
    assert retry().startswith("DRY RUN")
    outbox_rows = "SELECT count(*) FROM learning.experience_outbox WHERE event_id=%s"
    assert rows(db, outbox_rows, event) == [(0,)]
    assert retry("--apply").startswith("published at sequence")
    assert rows(db, outbox_rows, event) == [(1,)]
    with pytest.raises(ValueError, match="QUARANTINE_NOT_FOUND"):
        retry("--apply")


def test_operator_roles_are_separate_and_hold_no_tables(database):
    db = database
    with connect(db.admin) as conn:
        assert conn.execute(
            "SELECT rolcanlogin,rolsuper FROM pg_roles WHERE rolname='buddy_learning_operator'"
        ).fetchone() == (False, False)
    stream = "stream_" + "a" * 32
    for role in ("buddy_learning_feed", "buddy_workflow_worker", "buddy_learning_reviewer"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            act(db, role, "enroll", "--stream", stream, "--approval-id", uuid4(), "--apply")
    for statement in (
        "SELECT 1 FROM learning.experience_outbox",
        "INSERT INTO learning.feed_delivery_offsets(consumer_id,stream_id) VALUES ('x','y')",
        "DELETE FROM learning.operator_actions",
        "SELECT 1 FROM goals.goals",
    ):
        with connect(db.admin) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SET ROLE buddy_learning_operator")
            conn.execute(statement)
    with pytest.raises(SystemExit):
        operate.parser().parse_args(
            ["enroll", "--stream", stream, "--approval-id", str(uuid4())[:3]]
        )
