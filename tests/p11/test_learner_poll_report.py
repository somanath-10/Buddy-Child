"""Exercise the one-shot status and persistence with disposable learner databases."""

import pytest
from conftest import connect
from p09.test_ingestion import entry, root_event

from child_ai.ingestion import pull_worker
from child_ai.ingestion.pull_worker import PollReport, PullWorker
from child_ai.store import Store
from common.experience import canonical
from common.strict_json import decode_json


@pytest.mark.integration
@pytest.mark.gate("P09-T12")
def test_poll_status_distinguishes_idle_progress_checkpoint_and_durable_quarantine(
    learner_database,
    restored_database,
    monkeypatch,
    capsys,
):
    event = root_event(1)
    stream = event["stream_id"]

    class FeedFixture:
        high = 0
        floor = 0
        ack = 0
        failure = False

        def request(self, method, path, body=None):
            if method == "POST":
                assert path.endswith("/ack")
                self.ack = decode_json(body)["through_seq"]
                return 200, body
            if "/events?" not in path:
                return 200, canonical(
                    {
                        "schema_version": 2,
                        "next_after": None,
                        "streams": [
                            {
                                "stream_id": stream,
                                "high_watermark": self.high,
                                "retention_floor": self.floor,
                                "through_seq": self.ack,
                            }
                        ],
                    }
                )
            if self.failure:
                return 503, b"{}"
            after = int(path.split("after_seq=")[1].split("&")[0])
            if after < self.floor:
                return 409, b'{"error":"CHECKPOINT_REQUIRED"}'
            events = [entry(event)] if self.high > after else []
            return 200, canonical(
                {
                    "schema_version": 2,
                    "stream_id": stream,
                    "after_seq": after,
                    "events": events,
                    "high_watermark": self.high,
                    "next_after_seq": after + len(events),
                    "has_more": False,
                }
            )

    feed = FeedFixture()
    token = "a" * 64
    with (
        connect(learner_database.learner, autocommit=True) as original,
        connect(restored_database.learner, autocommit=True) as restored,
    ):
        store = Store(original)
        worker = PullWorker(store, feed)
        idle = worker.poll_report()
        assert idle == PollReport(0, 1, 0, 0, 0, False)
        assert idle.status == "idle_in_page" and idle.exit_code == 0

        feed.high = 1
        progress = worker.poll_report()
        assert progress == PollReport(1, 1, 0, 0, 0, False)
        assert progress.status == "progress" and progress.exit_code == 0
        assert feed.ack == store.cursor(stream) == 1
        feed.floor = 1

        recovering = Store(restored)
        blocked = PullWorker(recovering, feed).poll_report()
        assert blocked == PollReport(0, 1, 0, 1, 0, False)
        assert blocked.status == "degraded" and blocked.exit_code == 2
        assert recovering.cursor(stream) == 0

        # The CLI uses a separate real PostgreSQL connection. This test
        # supplies only synthetic protocol replies, not the upstream service.
        monkeypatch.setattr(pull_worker, "FeedClient", lambda *args, **kwargs: feed)
        monkeypatch.setattr("sys.argv", ["pull_worker", "--once"])
        monkeypatch.setenv("CHILD_FEED_TOKEN", token)
        monkeypatch.setenv("CHILD_FEED_SIGNING_KEY", "b" * 64)
        monkeypatch.setenv("CHILD_DB_HOST", restored_database.learner.host)
        monkeypatch.setenv("CHILD_DB_PORT", str(restored_database.learner.port))
        monkeypatch.setenv("CHILD_DB_NAME", restored_database.learner.name)
        monkeypatch.setenv("CHILD_DB_USER", restored_database.learner.user)
        monkeypatch.setenv(
            "CHILD_DB_PASSWORD", restored_database.learner.password.get_secret_value()
        )
        feed.failure = True
        assert pull_worker.main() == 1
        msg = capsys.readouterr().out
        assert "status=degraded" in msg and "failed=1" in msg
        assert token not in msg and stream not in msg
        feed.failure = False
        assert pull_worker.main() == 2
        msg = capsys.readouterr().out
        assert "scope=feed_stream_list status=degraded pages=1" in msg
        assert "checkpoint_required=1" in msg and "quarantined=0" in msg
        assert token not in msg and stream not in msg

        recovering.reject_page(stream)
        assert pull_worker.main() == 2
        msg = capsys.readouterr().out
        assert "checkpoint_required=0" in msg and "quarantined=1" in msg
        assert token not in msg and stream not in msg
        assert recovering.cursor(stream) == 0 and feed.ack == 1


def _paged_feed(pages, gap_stream=None):
    """Synthetic stream-list pages; one optional stream returns an in-page gap forever."""

    class Feed:
        lists = 0

        def request(self, method, path, body=None):
            if "/events?" in path:
                stream = path.split("/streams/")[1].split("/")[0]
                events = [{"seq": 2}] if stream == gap_stream else []
                return 200, canonical(
                    {
                        "schema_version": 2,
                        "stream_id": stream,
                        "after_seq": 0,
                        "events": events,
                        "high_watermark": 5 if events else 0,
                        "next_after_seq": len(events),
                        "has_more": bool(events),
                    }
                )
            Feed.lists += 1
            index = 0
            if "after=" in path:
                after = path.split("after=")[1]
                index = next(i for i, page in enumerate(pages) if page[-1] == after) + 1
            page = pages[index]
            return 200, canonical(
                {
                    "schema_version": 2,
                    "streams": [
                        {
                            "stream_id": stream,
                            "high_watermark": 5 if stream == gap_stream else 0,
                            "retention_floor": 0,
                            "through_seq": 0,
                        }
                        for stream in page
                    ],
                    "next_after": page[-1] if index + 1 < len(pages) else None,
                }
            )

    return Feed()


class _GapStore:
    def blocked(self, stream):
        return False

    def cursor(self, stream):
        return 0

    def apply(self, stream, entry):
        return "gap"

    def ack_point(self, stream):
        return None

    def reject_page(self, stream):
        raise AssertionError("an in-page gap is not a malformed page")


@pytest.mark.unit
@pytest.mark.gate("P09-T12")
def test_once_checks_every_stream_list_page_not_only_the_first():
    streams = [f"stream_{i:032x}" for i in range(1, 6)]
    pages = [streams[:2], streams[2:4], streams[4:]]
    feed = _paged_feed(pages, gap_stream=streams[4])
    report = PullWorker(_GapStore(), feed, limit=2).poll_all_pages()
    assert report == PollReport(0, 5, 0, 0, 1, False, scope="feed_stream_list", pages=3)
    assert report.exit_code == 2 and feed.lists == 3
    assert "scope=feed_stream_list status=degraded pages=3 streams_checked=5" in report.summary()
    capped = PullWorker(_GapStore(), _paged_feed(pages), limit=2).poll_all_pages(max_pages=2)
    assert (capped.pages, capped.streams_checked, capped.continuation) == (2, 4, True)


@pytest.mark.unit
@pytest.mark.gate("P09-T12")
def test_service_loop_reports_a_stalled_stream_instead_of_backing_off_silently(caplog, monkeypatch):
    stream = "stream_" + "1" * 32
    worker = PullWorker(_GapStore(), _paged_feed([[stream]], gap_stream=stream))
    clock = iter([0.0, 1.0, 2.0, 400.0, 401.0])
    monkeypatch.setattr(pull_worker.time, "monotonic", lambda: next(clock))
    alarm = pull_worker._Alarm()
    with caplog.at_level("WARNING", logger=pull_worker.__name__):
        for _ in range(4):
            report = worker.poll_report()
            assert report.gaps == 1 and report.exit_code == 2
            alarm.update(report.problems() or None, report.summary())
        alarm.update(None)
    messages = [record.getMessage() for record in caplog.records]
    # Logged once on entry, repeated after the interval, then the recovery.
    assert len(messages) == 3 and "status=degraded" in messages[0] and "gaps=1" in messages[0]
    assert messages[1] == messages[0] and messages[2] == "Learner poll recovered"
    assert all(stream not in message for message in messages)


@pytest.mark.unit
@pytest.mark.gate("P09-T12")
def test_alarm_treats_a_failing_stream_backing_off_as_one_condition():
    failed = PollReport(0, 1, 0, 0, 0, False, failed=1)
    deferred = PollReport(0, 1, 0, 0, 0, False, deferred=1)
    assert failed.problems() == deferred.problems() == ("failed",)
    assert PollReport(3, 1, 0, 0, 0, False).problems() == ()
