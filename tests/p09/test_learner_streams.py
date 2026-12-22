"""One bad stream is reported alone, and a rewritten producer history stops for review."""

import pytest
from conftest import connect
from p09.test_ingestion import entry, root_event

from child_ai.ingestion.pull_worker import FeedUnavailable, PullWorker
from child_ai.store import Store
from common.experience import canonical

pytestmark = [pytest.mark.integration, pytest.mark.chaos]
GOOD, BAD = "stream_" + "1" * 32, "stream_" + "2" * 32


class Feed:
    """Serve one event per stream; fail or contradict a stream on request."""

    def __init__(self):
        self.down = set()
        self.rewritten = set()
        self.paths = []

    def request(self, method, path, body=None):
        if method == "POST":
            return 200, body
        if "/events?" not in path:
            return 200, canonical(
                {
                    "schema_version": 2,
                    "next_after": None,
                    "streams": [
                        {
                            "stream_id": stream,
                            "high_watermark": 1,
                            "retention_floor": 0,
                            "through_seq": 0,
                        }
                        for stream in (GOOD, BAD)
                    ],
                }
            )
        self.paths.append(path)
        stream = GOOD if GOOD in path else BAD
        if stream in self.down:
            return 503, b"{}"
        after = int(path.split("after_seq=")[1].split("&")[0])
        if after and stream in self.rewritten:
            return 409, b'{"error":"LINEAGE_MISMATCH"}'
        key = "event_" + stream[-1] * 32
        events = [] if after else [entry(root_event(1, stream=stream, key=key))]
        return 200, canonical(
            {
                "schema_version": 2,
                "stream_id": stream,
                "after_seq": after,
                "events": events,
                "high_watermark": 1,
                "next_after_seq": after + len(events),
                "has_more": False,
            }
        )


@pytest.fixture
def database(learner_postgres):
    from p09_support import isolated_learner_database

    with isolated_learner_database(*learner_postgres, through=None) as db:
        yield db


@pytest.mark.gate("P09-T06")
def test_failed_stream_backs_off_alone_and_recovers(database):
    now = [100.0]
    feed = Feed()
    feed.down.add(BAD)
    with connect(database.learner, autocommit=True) as conn:
        store = Store(conn)
        worker = PullWorker(store, feed, clock=lambda: now[0])
        first = worker.poll_report()
        assert (first.applied, first.failed, first.exit_code) == (1, 1, 1)
        assert store.cursor(GOOD) == 1 and store.cursor(BAD) == 0

        def attempts():
            return sum(BAD in path for path in feed.paths)

        waits = []
        for _ in range(12):
            assert worker.poll_report().deferred == 1  # Still inside its own delay.
            before, started = attempts(), now[0]
            while attempts() == before:
                now[0] += 1
                worker.poll_report()
            waits.append(now[0] - started)
        assert waits == sorted(waits) and waits[0] == 2 and waits[-1] == 300
        with pytest.raises(FeedUnavailable):
            now[0] += 300
            worker.poll()
        feed.down.clear()
        now[0] += 300
        recovered = worker.poll_report()
        assert (recovered.applied, recovered.status) == (1, "progress")
        assert worker.poll_report().status == "idle_in_page"


@pytest.mark.gate("P09-T03")
@pytest.mark.security
def test_rewritten_history_is_quarantined_without_touching_applied_state(database):
    feed = Feed()
    with connect(database.learner, autocommit=True) as conn:
        store = Store(conn)
        worker = PullWorker(store, feed)
        assert worker.poll_report().applied == 2
        point = store.ack_point(BAD)
        before = store.checksum(BAD), store.effective(BAD), store.cursor(BAD)
        feed.rewritten.add(BAD)
        report = worker.poll_report()
        assert (report.lineage_mismatch, report.quarantined, report.exit_code) == (1, 0, 2)
        # The learner named exactly what it had applied, so the feed could compare it.
        assert f"&last_event_id={point[1]}&last_event_digest={point[2]}" in feed.paths[-1]
        calls = len(feed.paths)
        assert worker.poll_report().lineage_mismatch == 1
        assert [GOOD in path for path in feed.paths[calls:]] == [True]
        assert (store.checksum(BAD), store.effective(BAD), store.cursor(BAD)) == before
        assert not store.lineage_mismatch(GOOD) and store.cursor(GOOD) == 1
    with connect(database.admin) as admin:
        assert admin.execute("SELECT stream_id,code FROM learner.quarantine").fetchall() == [
            (BAD, "LINEAGE_MISMATCH")
        ]
