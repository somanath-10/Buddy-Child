import http.client
import time

import psycopg
import pytest
from conftest import connect

from child_ai.ingestion.pull_worker import FeedClient, FeedUnavailable, PullWorker
from child_ai.store import Store
from common.experience import canonical, digest
from common.feed_auth import feed_signature


def root_event(seq, *, stream=None, key=None):
    return {
        "schema_version": 2,
        "stream_id": stream or "stream_" + "b" * 32,
        "seq": seq,
        "event_id": key or f"event_{seq:032x}",
        "occurred_at": "2026-12-17T04:00:00Z",
        "outcome_opaque_id": f"outcome_{seq:032x}",
        "event_type": "verified_outcome",
        "task_type": "regression_test",
        "strategy_id": "test_first",
        "strategy_version": 1,
        "complexity": "low",
        "environment": "synthetic",
        "agent_major_version": 1,
        "selector_version": 1,
        "verification_rule_version": 1,
        "duration_ms": 12,
        "label": "success",
        "test_passed": True,
        "criteria_passed": True,
        "security_passed": True,
    }


def change(original, seq, revision, *, delete=False):
    event = {
        **{
            k: original[k]
            for k in ("schema_version", "stream_id", "occurred_at", "outcome_opaque_id")
        },
        "seq": seq,
        "event_id": f"event_{seq:032x}",
        "event_type": "tombstone" if delete else "correction",
        "original_event_id": original["event_id"],
        "correction_revision": revision,
        "reason": "authorized_deletion" if delete else "verified_regression",
    }
    if not delete:
        event.update(
            {
                "verification_rule_version": 1,
                "label": "failure",
                "test_passed": False,
                "criteria_passed": True,
                "security_passed": True,
            }
        )
    return event


def entry(event):
    return {"seq": event["seq"], "event": event, "digest": digest(event)}


@pytest.mark.gate("P09-T02")
@pytest.mark.integration
def test_p09_t02_learner_sql_rolls_back_before_commit(learner_database, record_property):
    event = root_event(1)
    stream = event["stream_id"]
    with connect(learner_database.learner, autocommit=True) as conn:

        def conflict():
            conn.execute("SELECT 1/0")

        with pytest.raises(psycopg.errors.DivisionByZero):
            Store(conn, precommit=conflict).apply(stream, entry(event))
        store = Store(conn)
        with conn.transaction():
            with pytest.raises(ValueError, match="independent transaction"):
                store.apply(stream, entry(event))
            with pytest.raises(ValueError, match="independent transaction"):
                store.ack_point(stream)
        assert store.cursor(stream) == 0
        assert store.effective(stream) == [] and store.ack_point(stream) is None
        assert store.apply(stream, entry(event)) == "applied"
        assert store.apply(stream, entry(event)) == "duplicate"
        assert store.cursor(stream) == 1 and len(store.effective(stream)) == 1
        record_property("effective_contributions_after_retry", 1)
    with connect(learner_database.learner, autocommit=True) as restarted:
        assert Store(restarted).ack_point(stream) == (1, event["event_id"], digest(event))


@pytest.mark.gate("P09-T03")
@pytest.mark.integration
@pytest.mark.parametrize("collision", ["event_id", "seq"])
def test_p09_t03_learner_gap_and_collision(learner_database, collision, record_property):
    first, second, third = (root_event(i) for i in (1, 2, 3))
    stream = first["stream_id"]
    with connect(learner_database.learner, autocommit=True) as conn:
        store = Store(conn)
        assert store.apply(stream, entry(first)) == "applied"
        assert store.apply(stream, entry(third)) == "gap"
        assert store.cursor(stream) == 1 and not store.blocked(stream)
        assert store.apply(stream, entry(second)) == "applied"
        assert store.apply(stream, entry(third)) == "applied"
        before = store.checksum(stream)
        conflict = (
            root_event(4, key=first["event_id"])
            if collision == "event_id"
            else root_event(3, key="event_" + "a" * 32)
        )
        assert store.apply(stream, entry(conflict)) == "quarantined"
        assert store.apply(stream, entry(root_event(4))) == "blocked"
        assert store.checksum(stream) == before
        assert store.cursor(stream) == 3 and store.blocked(stream)
        record_property("cursor_before_gap_repair", 1)
        record_property("cursor_after_blocking_collision", 3)


@pytest.mark.gate("P09-T03")
@pytest.mark.integration
@pytest.mark.load
def test_p09_t03_learner_load_1000(learner_database, record_property):
    stream = root_event(1)["stream_id"]
    started = time.monotonic()
    with connect(learner_database.learner, autocommit=True) as conn:
        store = Store(conn)
        for i in range(1, 1001):
            assert store.apply(stream, entry(root_event(i))) == "applied"
        assert store.cursor(stream) == len(store.effective(stream)) == 1000
    record_property("applied_synthetic_events", 1000)
    record_property("elapsed_ms", int((time.monotonic() - started) * 1000))


@pytest.mark.gate("P09-T04")
@pytest.mark.integration
@pytest.mark.parametrize(
    "change_fields",
    [
        {"raw_prompt": "synthetic-test-secret-should-never-appear"},
        {"schema_version": 42},
    ],
)
def test_p09_t04_privacy_and_unknown_version(learner_database, change_fields, caplog):
    event = root_event(1)
    stream = event["stream_id"]
    with connect(learner_database.learner, autocommit=True) as conn:
        store = Store(conn)
        assert store.apply(stream, entry({**event, **change_fields})) == "quarantined"
        assert store.apply(stream, entry(event)) == "blocked"
        assert store.cursor(stream) == 0 and store.effective(stream) == []
        rows = conn.execute("SELECT stream_id,at_seq,code FROM learner.quarantine").fetchall()
        assert rows == [(stream, 1, "INVALID_ENVELOPE")]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM learner.quarantine")
    assert "synthetic-test-secret" not in caplog.text


@pytest.mark.gate("P09-T05")
@pytest.mark.gate("P09-T11")
@pytest.mark.integration
def test_p09_t05_t11_correction_tombstone_and_no_resurrection(learner_database):
    original = root_event(1)
    stream = original["stream_id"]
    correction = change(original, 2, 1)
    tombstone = change(original, 3, 2, delete=True)
    with connect(learner_database.learner, autocommit=True) as conn:
        store = Store(conn)
        assert store.apply(stream, entry(correction)) == "gap"
        assert store.cursor(stream) == 0 and store.effective(stream) == []
        assert store.apply(stream, entry(original)) == "applied"
        assert store.apply(stream, entry(correction)) == "applied"
        assert store.apply(stream, entry(correction)) == "duplicate"
        [effective] = store.effective(stream)
        assert (effective["event_id"], effective["label"]) == (original["event_id"], "failure")
        assert store.apply(stream, entry(tombstone)) == "applied"
        assert store.effective(stream) == []
        assert store.apply(stream, entry(tombstone)) == "duplicate"
        restore = change(original, 4, 3)
        assert store.apply(stream, entry(restore)) == "quarantined"
        assert store.cursor(stream) == 3 and store.effective(stream) == []
        assert conn.execute("SELECT kind FROM learner.receipts ORDER BY seq").fetchall() == [
            ("verified_outcome",),
            ("correction",),
            ("tombstone",),
        ]


@pytest.mark.gate("P09-T03")
@pytest.mark.integration
def test_p09_t03_invalid_order_in_real_poll_preserves_prefix(learner_database):
    first, second, third = (root_event(i) for i in (1, 2, 3))
    stream = first["stream_id"]

    class ScriptedFeed:
        caught = 0
        first_page = True

        def request(self, method, path, body=None):
            if method == "POST":
                assert path.endswith("/ack")
                self.caught += 1
                return 200, body
            if "/events?" not in path:
                return 200, canonical(
                    {
                        "schema_version": 2,
                        "next_after": None,
                        "streams": [
                            {
                                "stream_id": stream,
                                "high_watermark": 3,
                                "retention_floor": 0,
                                "through_seq": self.caught,
                            }
                        ],
                    }
                )
            if self.first_page:
                assert "after_seq=0&" in path
                self.first_page = False
                events, after = [first, third, second], 0
            else:
                assert "after_seq=1&" in path
                events, after = [second, third], 1
            return 200, canonical(
                {
                    "schema_version": 2,
                    "stream_id": stream,
                    "after_seq": after,
                    "events": [entry(row) for row in events],
                    "high_watermark": 3,
                    "next_after_seq": 3,
                    "has_more": False,
                }
            )

    with connect(learner_database.learner, autocommit=True) as conn:
        store = Store(conn)
        worker = PullWorker(store, ScriptedFeed())
        assert worker.poll() == 1 and store.cursor(stream) == 1
        assert worker.poll() == 2 and store.cursor(stream) == 3


@pytest.mark.gate("P09-T07")
@pytest.mark.security
def test_p09_t07_client_fixed_route_and_exact_hmac(monkeypatch):
    token, key = "e" * 64, "f" * 64
    data = b'{"schema_version":2,"streams":[],"next_after":null}'
    stream_path = "/internal/v1/learning/streams?limit=50"

    class Response:
        status = 200
        signature = ""
        body = data

        def getheaders(self):
            return [("X-Buddy-Feed-Signature", self.signature)]

        def read(self, cap):
            return self.body[:cap]

    class Connection:
        altered = False
        calls = 0

        def __init__(self, host, port, *, timeout):
            assert (host, port, timeout) == ("learning-feed", 8080, 3)

        def request(self, method, path, body, headers):
            Connection.calls += 1
            assert (method, path, body) == ("GET", stream_path, None)
            nonce = headers["X-Buddy-Feed-Nonce"]
            self.response = Response()
            self.response.signature = feed_signature(key, nonce, 200, data)
            if self.altered:
                self.response.body = b'{"unexpected":1}'

        def getresponse(self):
            return self.response

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    with pytest.raises(ValueError):
        FeedClient("other-service", 8080, token, key)
    with pytest.raises(ValueError):
        FeedClient("learning-feed", 8080, token, token)
    client = FeedClient("learning-feed", 8080, token, key)
    with pytest.raises(ValueError):
        client.request("POST", "/api/v1/goals", b"{}")
    assert client.request("GET", stream_path) == (200, data)
    Connection.altered = True
    with pytest.raises(FeedUnavailable):
        client.request("GET", stream_path)
    assert Connection.calls == 2


@pytest.mark.unit
def test_learner_migrations_resolve_independently_of_working_directory(tmp_path, monkeypatch):
    import importlib

    import child_ai.migrate as migrate

    monkeypatch.chdir(tmp_path)
    reloaded = importlib.reload(migrate)
    assert reloaded._MIGRATIONS and all(
        path.is_absolute() and path.is_file() for path in reloaded._MIGRATIONS
    )
