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
        assert "scope=feed_stream_page status=degraded" in msg
        assert "checkpoint_required=1" in msg and "quarantined=0" in msg
        assert token not in msg and stream not in msg

        recovering.reject_page(stream)
        assert pull_worker.main() == 2
        msg = capsys.readouterr().out
        assert "checkpoint_required=0" in msg and "quarantined=1" in msg
        assert token not in msg and stream not in msg
        assert recovering.cursor(stream) == 0 and feed.ack == 1
