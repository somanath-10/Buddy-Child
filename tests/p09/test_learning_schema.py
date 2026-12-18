"""P09 PostgreSQL least-privilege checks for producer and delivery identities."""

import secrets

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from psycopg import sql
from pydantic import SecretStr

pytestmark = [pytest.mark.integration, pytest.mark.security]


@pytest.mark.gate("P09-T07")
@pytest.mark.gate("P09-T08")
@pytest.mark.gate("P09-T09")
def test_learning_roles_functions_and_explicit_stream_enrolment(github_database, record_property):
    db = github_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0010_learning_boundary")
    password = secrets.token_hex(32)
    feed = db.admin.model_copy(
        update={"user": "buddy_learning_feed", "password": SecretStr(password)}
    )
    with connect(db.admin) as conn:
        conn.execute(
            sql.SQL("ALTER ROLE buddy_learning_feed PASSWORD {}").format(sql.Literal(password))
        )
        before = conn.execute("""
            SELECT has_database_privilege('buddy_learner',current_database(),'CONNECT'),
                   has_database_privilege('buddy_learning_feed',current_database(),'CONNECT'),
                   has_schema_privilege('buddy_learning_feed','goals','USAGE'),
                   has_schema_privilege('buddy_learning_feed','verification','USAGE')
            """).fetchone()
        assert before == (False, True, False, False)
        [stream] = conn.execute(
            "INSERT INTO learning.experience_streams(project_id) VALUES (%s) RETURNING stream_id",
            (db.project_a,),
        ).fetchone()
        [other] = conn.execute(
            "INSERT INTO learning.experience_streams(project_id) VALUES (%s) RETURNING stream_id",
            (db.project_b,),
        ).fetchone()
        assert stream.startswith("stream_") and len(stream) == 39 and stream != other
    with connect(feed) as conn:
        assert (
            conn.execute("SELECT * FROM learning.list_streams('learner_fixture','',50)").fetchall()
            == []
        )
    with connect(db.admin) as conn:
        conn.execute(
            "INSERT INTO learning.feed_delivery_offsets(consumer_id,stream_id) VALUES (%s,%s)",
            ("learner_fixture", stream),
        )
        conn.execute(
            "INSERT INTO learning.feed_delivery_offsets(consumer_id,stream_id) VALUES (%s,%s)",
            ("foreign_learner", other),
        )
    with connect(feed) as conn:
        assert (
            conn.execute("SELECT * FROM learning.list_streams('foreign_learner','',50)").fetchall()
            == []
        )
        assert conn.execute(
            "SELECT learning.read_page('foreign_learner',%s,0,50)", (other,)
        ).fetchone() == ({"error": "NOT_FOUND"},)
        assert conn.execute(
            "SELECT learning.ack('foreign_learner',%s,1,'bogus',%s)", (other, "0" * 64)
        ).fetchone() == ({"error": "NOT_FOUND"},)
        assert conn.execute(
            "SELECT * FROM learning.list_streams('learner_fixture','',50)"
        ).fetchall() == [(stream, 0, 0, 0)]
        [page] = conn.execute(
            "SELECT learning.read_page('learner_fixture',%s,0,50)", (stream,)
        ).fetchone()
        assert page == {
            "schema_version": 2,
            "stream_id": stream,
            "after_seq": 0,
            "events": [],
            "high_watermark": 0,
            "next_after_seq": 0,
            "has_more": False,
        }
        assert conn.execute(
            "SELECT learning.read_page('learner_fixture',%s,0,50)", (other,)
        ).fetchone() == ({"error": "NOT_FOUND"},)
        assert conn.execute(
            "SELECT learning.ack('learner_fixture',%s,1,'not_served',%s)", (stream, "0" * 64)
        ).fetchone() == ({"error": "ACK_REJECTED"},)
    for forbidden in (
        "SELECT * FROM learning.experience_streams",
        "SELECT * FROM learning.requests",
        "SELECT * FROM learning.experience_outbox",
        "UPDATE learning.feed_delivery_offsets SET through_seq=7",
        "UPDATE goals.goals SET status='COMPLETED'",
        "SELECT learning.prepare_outcome(gen_random_uuid())",
        "SELECT learning.publish_outcome(gen_random_uuid(),'{}')",
        "SELECT learning.append_event(gen_random_uuid(),'{}')",
        "SELECT learning.quarantine_outcome(gen_random_uuid())",
    ):
        with connect(feed) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(forbidden)
    with connect(db.worker) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT learning.read_page('learner_fixture',%s,0,50)", (stream,))
    with connect(db.worker) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("SELECT learning.publish_outcome(gen_random_uuid(),'{}')")
    with connect(db.admin) as conn:
        [canonical] = conn.execute(
            """SELECT learning.canonical('{"z":false,"a":1,"ts":"2026-01-01T00:00:00Z"}')"""
        ).fetchone()
        assert canonical == '{"a":1,"ts":"2026-01-01T00:00:00Z","z":false}'
        assert conn.execute(
            "SELECT served_through,through_seq FROM learning.feed_delivery_offsets"
            " WHERE consumer_id='learner_fixture'"
        ).fetchone() == (0, 0)
    record_property("feed_direct_sql_denials", 9)
    record_property("target_streams_authorized", 1)
    record_property("foreign_streams_returned", 0)
