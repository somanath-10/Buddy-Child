"""Real PostgreSQL and process integration for the learner-only feed."""

import json
import secrets

import psycopg
import pytest
from conftest import connect
from fastapi.testclient import TestClient
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p09_support import CONSUMER, FEED_PATH, ack_for, create_events, feed_process, rows

from buddy.gateway.app import create_app as gateway
from buddy.learning_boundary.service import create_app
from child_ai.ingestion.pull_worker import FeedUnavailable, PullWorker
from child_ai.store import Store
from common.experience import validate_page

pytestmark = [pytest.mark.integration]


def offsets(db):
    return rows(
        db,
        """
        SELECT served_through,through_seq,last_event_id,last_event_digest
        FROM learning.feed_delivery_offsets WHERE consumer_id=%s AND stream_id=%s
        """,
        CONSUMER,
        db.stream,
    )


@pytest.mark.gate("P09-T08")
@pytest.mark.gate("P09-T09")
@pytest.mark.security
def test_feed_pages_only_authorized_contiguous_events_and_narrow_exact_ack(
    learning_database, encrypted_blobs, record_property
):
    db = learning_database
    with connect(db.admin) as conn:
        (foreign_stream,) = conn.execute(
            "INSERT INTO learning.experience_streams(project_id) VALUES (%s) RETURNING stream_id",
            (db.project_b,),
        ).fetchone()
    auth = {"Authorization": f"Bearer {db.token}"}
    event_path = f"{FEED_PATH}/{db.stream}/events"
    ack_path = f"{FEED_PATH}/{db.stream}/ack"
    with TestClient(
        create_app(db.feed, token=db.token, signing_key=db.signing_key, consumer=CONSUMER)
    ) as api:
        response = api.get(FEED_PATH, headers=auth)
        assert response.status_code == 200
        assert [row["stream_id"] for row in response.json()["streams"]] == [db.stream]
        assert api.get(event_path).status_code == 401
        assert (
            api.get(
                event_path, headers={"Authorization": f"Bearer {secrets.token_hex(32)}"}
            ).status_code
            == 401
        )
        assert (
            api.get(f"{FEED_PATH}/{foreign_stream}/events?after_seq=0", headers=auth).status_code
            == 404
        )
        for raw_query in (
            "after_seq=-1&limit=1",
            "after_seq=0&limit=0",
            "after_seq=0&limit=101",
            "after_seq=0&limit=1&repo=demo-a",
            "after_seq=0&after_seq=1&limit=1",
        ):
            assert api.get(f"{event_path}?{raw_query}", headers=auth).status_code == 400
        assert api.post(event_path, headers=auth, json={}).status_code in (404, 405)
        assert api.post("/internal/v1/learning/ingestion", headers=auth, json={}).status_code == 404
        empty = api.get(event_path, params={"after_seq": 0, "limit": 1}, headers=auth)
        assert empty.status_code == 200
        assert validate_page(empty.json())["events"] == []
        assert empty.json()["high_watermark"] == 0
        assert offsets(db) == [(0, 0, None, None)]

        goal = create_events(db, encrypted_blobs)
        # Reading sequence 2 first does not authorize ACKing unserved sequence 1.
        skip = api.get(event_path, params={"after_seq": 1, "limit": 1}, headers=auth)
        assert skip.status_code == 200
        [second] = validate_page(skip.json())["events"]
        end = ack_for(second)
        assert end["through_seq"] == 2
        assert api.post(ack_path, headers=auth, json=end).status_code == 409
        assert offsets(db) == [(0, 0, None, None)]

        response = api.get(event_path, params={"after_seq": 0, "limit": 1}, headers=auth)
        assert response.status_code == 200
        first_page = validate_page(response.json())
        assert (
            first_page["high_watermark"],
            first_page["next_after_seq"],
            first_page["has_more"],
        ) == (2, 1, True)
        [first] = first_page["events"]
        initial = ack_for(first)
        assert api.post(ack_path, headers=auth, json=end).status_code == 409
        ok = api.post(ack_path, headers=auth, json=initial)
        assert ok.status_code in (200, 204)
        assert offsets(db) == [(1, 1, initial["last_event_id"], initial["last_event_digest"])]
        response = api.get(event_path, params={"after_seq": 1, "limit": 100}, headers=auth)
        assert response.status_code == 200
        last_page = validate_page(response.json())
        assert last_page["events"] == [second]
        assert last_page["next_after_seq"] == 2 and not last_page["has_more"]
        for change in (
            {"through_seq": 3},
            {"last_event_digest": "0" * 64},
            {"last_event_id": f"event_{secrets.token_hex(16)}"},
        ):
            assert api.post(ack_path, headers=auth, json={**end, **change}).status_code == 409
        for change in ({"consumer_id": "another-learner"}, {"stream_id": foreign_stream}):
            assert api.post(ack_path, headers=auth, json={**end, **change}).status_code == 403
        assert (
            api.post(
                f"{FEED_PATH}/{foreign_stream}/ack",
                headers=auth,
                json={**end, "stream_id": foreign_stream},
            ).status_code
            == 404
        )
        ack = api.post(ack_path, headers=auth, json=end)
        assert ack.status_code in (200, 204)
        receipt = offsets(db)
        assert receipt == [(2, 2, end["last_event_id"], end["last_event_digest"])]
        duplicate = api.post(ack_path, headers=auth, json=end)
        assert (duplicate.status_code, duplicate.content) == (ack.status_code, ack.content)
        assert api.post(ack_path, headers=auth, json=initial).status_code == 409
        assert offsets(db) == receipt

    raw = json.dumps([first, second])
    for private in (
        str(goal),
        str(db.project_a),
        str(db.project_b),
        "demo-a",
        "calc.py",
        "object_ref",
        "raw_prompt",
        "evidence_refs",
    ):
        assert private not in raw
    assert rows(db, "SELECT status FROM goals.goals WHERE id=%s", goal) == [("COMPLETED",)]
    assert rows(db, "SELECT count(*) FROM executor.action_ledger") == [(2,)]
    record_property("bounded_two_page_sequences", [first["seq"], second["seq"]])
    record_property("unserved_ack_requests_denied", 2)
    record_property("duplicate_ack_mutated_offset", False)


class DropOneResponse:
    """Fault at the learner transport, after the authenticated request left the client."""

    def __init__(self, inner, path_end, *, after_delivery):
        self.inner, self.path_end = inner, path_end
        self.after_delivery, self.faults = after_delivery, 0

    def request(self, method, path, body=None):
        if not self.faults and path.split("?")[0].endswith(self.path_end):
            self.faults += 1
            if self.after_delivery:
                status, _ = self.inner.request(method, path, body)
                assert status in (200, 204)
            raise FeedUnavailable("synthetic lost response")
        return self.inner.request(method, path, body)


@pytest.mark.gate("P09-T02")
@pytest.mark.gate("P09-T06")
@pytest.mark.chaos
@pytest.mark.gate("P13-T03")
def test_offline_learner_restarts_retries_lost_responses_and_replays_same_state(
    learning_database, learner_database, restored_database, encrypted_blobs, record_property
):
    db = learning_database
    assert db.admin.port != learner_database.admin.port
    # Core completes against real operational infra while learner/service are not running.
    goal = create_events(db, encrypted_blobs)
    assert rows(db, "SELECT status FROM goals.goals WHERE id=%s", goal) == [("COMPLETED",)]
    assert offsets(db) == [(0, 0, None, None)]

    with feed_process(db) as client:
        with connect(learner_database.learner, autocommit=True) as learner:
            store = Store(learner)
            lost_pull = DropOneResponse(client, "/events", after_delivery=True)
            with pytest.raises(FeedUnavailable):
                PullWorker(store, lost_pull, consumer_id=CONSUMER).poll()
            assert store.cursor(db.stream) == 0 and not store.effective(db.stream)
            assert offsets(db)[0][:2] == (2, 0)
            lost_ack = DropOneResponse(client, "/ack", after_delivery=False)
            with pytest.raises(FeedUnavailable):
                PullWorker(store, lost_ack, consumer_id=CONSUMER).poll()
            assert store.cursor(db.stream) == 2 and len(store.effective(db.stream)) == 2
            assert offsets(db)[0][:2] == (2, 0)
            expected = store.checksum(db.stream), store.effective(db.stream)
        # Disconnect and restart the learner DB session after data commit and before ACK.
        with connect(learner_database.learner, autocommit=True) as restarted:
            store = Store(restarted)
            lost_reply = DropOneResponse(client, "/ack", after_delivery=True)
            with pytest.raises(FeedUnavailable):
                PullWorker(store, lost_reply, consumer_id=CONSUMER).poll()
            assert offsets(db)[0][:2] == (2, 2)
            assert PullWorker(store, client, consumer_id=CONSUMER).poll() == 0
            assert (store.checksum(db.stream), store.effective(db.stream)) == expected
        # Replay with an independent fresh DB below the producer's prior ACK. Never reset it.
        with connect(restored_database.learner, autocommit=True) as restored:
            replay = Store(restored)
            assert replay.cursor(db.stream) == 0
            worker = PullWorker(replay, client, consumer_id=CONSUMER, limit=1)
            for _ in range(3):
                worker.poll()
                if replay.cursor(db.stream) == 2:
                    break
            assert replay.cursor(db.stream) == 2
            assert (replay.checksum(db.stream), replay.effective(db.stream)) == expected
            assert offsets(db)[0][:2] == (2, 2)
    assert rows(db, "SELECT count(*) FROM verification.verified_outcomes") == [(2,)]
    record_property("learner_cursor_after_ack_loss", 2)
    record_property("learned_contributions_after_retries", 2)
    record_property("replay_digest_matches_after_restart", True)


@pytest.mark.gate("P09-T07")
@pytest.mark.security
def test_learner_transport_and_databases_cannot_change_operational_state(
    learning_database, learner_database, record_property
):
    db = learning_database
    auth = {"Authorization": f"Bearer {db.token}"}
    # Learner token is neither an owner token nor a generic API credential.
    with TestClient(gateway(db.settings, db.gateway)) as api:
        assert api.post("/api/v1/goals", headers=auth, json={}).status_code == 401
        assert api.get(FEED_PATH, headers=auth).status_code == 404
    with TestClient(
        create_app(db.feed, token=db.token, signing_key=db.signing_key, consumer=CONSUMER)
    ) as api:
        assert api.post("/api/v1/goals", headers=auth, json={}).status_code == 404
        assert api.get("/api/v1/goals", headers=auth).status_code == 404
    # Learner has no operational DB role and its independent DB contains no goal tables.
    other_db = db.admin.model_copy(
        update={
            "user": learner_database.learner.user,
            "password": learner_database.learner.password,
        }
    )
    with pytest.raises(psycopg.OperationalError), connect(other_db):
        pytest.fail("learner connected to the operational database")
    with connect(learner_database.learner) as child:
        names = child.execute(
            "SELECT to_regnamespace('goals'), to_regnamespace('learning'), current_user"
        ).fetchone()
        assert names == (None, None, learner_database.learner.user)
    # Even the feed service's operational DB credential cannot touch protected records.
    for statement in (
        "SELECT 1 FROM goals.goals",
        "UPDATE goals.goals SET status='COMPLETED' WHERE false",
        "DELETE FROM learning.experience_outbox WHERE false",
        "UPDATE learning.feed_delivery_offsets SET through_seq=1 WHERE false",
    ):
        with connect(db.feed) as feed, pytest.raises(psycopg.errors.InsufficientPrivilege):
            feed.execute(statement)
    assert offsets(db) == [(0, 0, None, None)]
    record_property("learner_cluster_separate", True)
    record_property("direct_feed_database_mutations_denied", 3)
