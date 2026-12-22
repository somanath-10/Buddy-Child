"""Stuck relay commands and unenrolled learning streams must be visible."""

import re

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal

from buddy.observability.snapshot import exposition

FOLDER = ROOT / "infrastructure/observability"


@pytest.mark.gate("P13-T02")
@pytest.mark.integration
def test_failed_relay_and_unenrolled_streams_are_projected(github_database):
    db = github_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    goal = create_workflow_goal(db)

    def fleet(error):
        with connect(db.admin) as conn:
            conn.execute("UPDATE workflow_bridge.deliveries SET last_error=%s", (error,))
            return exposition(conn.execute("SELECT * FROM observability.fleet()").fetchall())

    healthy = fleet(None)
    assert "buddy_monitor_workflow_outbox_pending 1" in healthy
    assert "buddy_monitor_workflow_outbox_failed 0" in healthy
    # Every error that ordinary delivery will not retry, not only an exhausted budget.
    for error in ("EXHAUSTED", "CONFLICT", "REJECTED"):
        report = fleet(error)
        assert "buddy_monitor_workflow_outbox_failed 1" in report
        assert "buddy_monitor_workflow_outbox_pending 0" in report
        assert str(goal) not in report
    with connect(db.admin) as conn:
        stream = conn.execute(
            """INSERT INTO learning.experience_streams(project_id) VALUES (%s)
               RETURNING stream_id""",
            (db.project_a,),
        ).fetchone()[0]
    assert "buddy_monitor_feed_unenrolled_streams 1" in fleet(None)
    with connect(db.admin) as conn:
        conn.execute(
            """INSERT INTO learning.feed_delivery_offsets(consumer_id,stream_id)
               VALUES ('learner_fixture',%s)""",
            (stream,),
        )
    report = fleet(None)
    assert "buddy_monitor_feed_unenrolled_streams 0" in report and stream not in report


@pytest.mark.gate("P13-T02")
@pytest.mark.contract
def test_every_alert_has_a_runbook_section_and_known_metric():
    from buddy.observability import snapshot

    known = snapshot._PLAIN | set(snapshot._GROUPED)
    guide = (ROOT / "docs/operations/P13-Fleet-Signal.md").read_text()
    anchors = {
        re.sub(r"[^a-z0-9 -]", "", line[4:].lower()).replace(" ", "-")
        for line in guide.splitlines()
        if line.startswith("### ")
    }
    rules = (FOLDER / "prometheus/rules.yml").read_text()
    alerts = re.findall(r"- alert: (\w+)", rules)
    linked = re.findall(r"runbook: docs/operations/P13-Fleet-Signal\.md#(\S+)", rules)
    assert "BuddyRelayCommandStuck" in alerts and len(linked) == len(alerts)
    assert set(linked) <= anchors
    assert set(re.findall(r"buddy_monitor_\w+", rules)) <= known
