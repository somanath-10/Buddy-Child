import psycopg
import pytest
from conftest import connect
from p09.test_ingestion import change, entry, root_event

from child_ai.statistics import read_statistics
from child_ai.store import Store


def counts(conn):
    return [
        (row.verification_rule_version, row.trials, row.successes, row.excluded)
        for row in read_statistics(conn)
    ]


@pytest.mark.gate("P10-T02")
@pytest.mark.integration
def test_p10_t02_revision_moves_exact_bin_atomically(learner_database, record_property):
    first = root_event(1)
    denied = {**root_event(2), "label": "denied", "test_passed": None}
    failure = {**root_event(3), "label": "failure", "criteria_passed": False}
    stream = first["stream_id"]
    revised = {**change(first, 4, 1), "verification_rule_version": 2}
    deletion = change(failure, 5, 1, delete=True)
    with connect(learner_database.learner, autocommit=True) as conn:
        store = Store(conn)
        for event in (first, denied, failure):
            assert store.apply(stream, entry(event)) == "applied"
        assert counts(conn) == [(1, 2, 1, 1)]
        before = store.checksum(stream)

        def rollback():
            conn.execute("SELECT 1/0")

        with pytest.raises(psycopg.errors.DivisionByZero):
            Store(conn, precommit=rollback).apply(stream, entry(revised))
        assert store.cursor(stream) == 3
        assert store.checksum(stream) == before
        assert counts(conn) == [(1, 2, 1, 1)]

        assert store.apply(stream, entry(revised)) == "applied"
        assert store.apply(stream, entry(revised)) == "duplicate"
        assert counts(conn) == [(1, 1, 0, 1), (2, 1, 0, 0)]
        assert store.apply(stream, entry(deletion)) == "applied"
        assert counts(conn) == [(1, 0, 0, 1), (2, 1, 0, 0)]
        assert read_statistics(conn, [stream]) == read_statistics(conn)
        assert not read_statistics(conn, ["stream_" + "a" * 32])
        assert not read_statistics(conn, [])
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE learner.strategy_stats SET successes=0")
        record_property("initial_trials", 2)
        record_property("final_trials", 1)
        record_property("final_excluded", 1)


@pytest.mark.gate("P10-T02")
@pytest.mark.integration
def test_p10_t02_never_collapses_other_context_dimensions(learner_database, record_property):
    exact_variations = [
        {},
        {"task_type": "repository_review"},
        {"complexity": "high"},
        {"environment": "authorized_pilot"},
        {"agent_major_version": 2},
        {"selector_version": 2},
        {"verification_rule_version": 2},
        {"strategy_id": "inspect_first"},
        {"strategy_version": 2},
    ]
    with connect(learner_database.learner, autocommit=True) as conn:
        store = Store(conn)
        for seq, variation in enumerate(exact_variations, 1):
            event = {**root_event(seq), **variation}
            assert store.apply(event["stream_id"], entry(event)) == "applied"
        other = root_event(1, stream="stream_" + "c" * 32, key="event_" + "f" * 32)
        assert store.apply(other["stream_id"], entry(other)) == "applied"
        rows = read_statistics(conn)
        assert len(rows) == len(exact_variations) + 1
        assert all((row.trials, row.successes, row.excluded) == (1, 1, 0) for row in rows)
        record_property("separately_bucketed_contexts", len(rows))


@pytest.mark.gate("P10-T11")
@pytest.mark.integration
def test_p10_t11_tombstone_replay_no_returned_trial(
    learner_database, restored_database, record_property
):
    original = root_event(1)
    stream = original["stream_id"]
    corrected = change(original, 2, 1)
    deleted = change(original, 3, 2, delete=True)
    unrelated = {**root_event(4), "label": "unknown", "test_passed": None}
    invalid = change(original, 5, 3)
    with (
        connect(learner_database.learner, autocommit=True) as old,
        connect(restored_database.learner, autocommit=True) as new,
    ):
        live, restored = Store(old), Store(new)
        for event in (original, corrected, deleted, unrelated):
            assert live.apply(stream, entry(event)) == "applied"
            assert restored.apply(stream, entry(event)) == "applied"
        assert live.apply(stream, entry(original)) == "duplicate"
        assert live.apply(stream, entry(invalid)) == "quarantined"
        assert restored.apply(stream, entry(invalid)) == "quarantined"
        assert live.checksum(stream) == restored.checksum(stream)
        assert live.cursor(stream) == restored.cursor(stream) == 4
        assert counts(old) == counts(new) == [(1, 0, 0, 1)]
        record_property("resurrected_trials", 0)
        record_property("replay_cursor", 4)


@pytest.mark.gate("P10-T02")
@pytest.mark.integration
def test_p10_t02_upgrades_p09_effective_contributions_only(
    learner_postgres, restored_database, record_property
):
    from p09_support import isolated_learner_database

    from child_ai import migrate

    admin, password = learner_postgres
    first = root_event(1)
    stream = first["stream_id"]
    revised = change(first, 2, 1)
    removed = root_event(3)
    events = first, revised, removed, change(removed, 4, 1, delete=True)
    with isolated_learner_database(admin, password, through=1) as db:
        with connect(db.learner, autocommit=True) as learner:
            store = Store(learner)
            for event in events:
                assert store.apply(stream, entry(event)) == "applied"
            with pytest.raises(psycopg.errors.UndefinedTable):
                read_statistics(learner)
            baseline = store.checksum(stream)
        with connect(db.admin, autocommit=True) as owner:
            migrate.upgrade(owner, password.get_secret_value(), through=3)
            migrate.upgrade(owner, password.get_secret_value(), through=3)
            assert owner.execute(
                "SELECT version FROM learner.migrations ORDER BY version"
            ).fetchall() == [(1,), (2,), (3,)]
        with (
            connect(db.learner, autocommit=True) as upgraded,
            connect(restored_database.learner, autocommit=True) as empty,
        ):
            replay = Store(empty)
            for event in events:
                assert replay.apply(stream, entry(event)) == "applied"
            assert Store(upgraded).checksum(stream) == replay.checksum(stream) == baseline
            assert counts(upgraded) == counts(empty) == [(1, 1, 0, 0)]
    record_property("upgraded_preexisting_events", len(events))
    record_property("post_upgrade_effective_trials", 1)
