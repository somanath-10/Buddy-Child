"""Bind real synthetic learner receipts to offline evaluation cutoffs and revisions."""

from copy import deepcopy
from datetime import timedelta

import pytest
from conftest import connect
from p09.test_ingestion import change, entry, root_event

from child_ai.evaluation.dataset import freeze_dataset, parse_dataset, verify_successor
from child_ai.evaluation.evaluator import replay_predictions
from child_ai.snapshots import load_active, publish_snapshot
from child_ai.store import Store
from common.advice_auth import parse_utc_time, utc_time


def _stamp(conn):
    # Deliberately sample after the ingest/snapshot transaction has committed.
    # A producer-controlled event timestamp is not a publication receipt.
    (now,) = conn.execute("SELECT clock_timestamp()").fetchone()
    return now


def _snapshot_fields(snapshot):
    return {
        "snapshot_available_at": utc_time(snapshot.available_at),
        "snapshot_data_as_of": utc_time(snapshot.data_as_of),
        "snapshot_watermark": snapshot.watermarks[0]["seq"],
    }


def _holdout(dataset):
    return {
        forecast.observation_id: forecast
        for forecast in replay_predictions(dataset)
        if forecast.split == "holdout"
    }


@pytest.mark.gate("P11-T01")
@pytest.mark.gate("P11-T07")
@pytest.mark.integration
@pytest.mark.e2e
def test_real_learner_correction_does_not_rewrite_historical_cutoffs(
    learner_database, record_property
):
    db = learner_database
    observations, verdicts = [], []
    stream = f"stream_{88:032x}"
    origins = []
    with (
        connect(db.learner, autocommit=True) as ingest,
        connect(db.admin, autocommit=True) as writer,
        connect(db.admin, autocommit=True) as reader,
    ):
        writer.execute("SET ROLE child_snapshot_writer")
        reader.execute("SET ROLE child_advice_reader")
        reader.execute("SET default_transaction_read_only=on")
        store = Store(ingest)
        backdated = utc_time(_stamp(ingest) - timedelta(hours=1))

        def record_verdict(observation, event):
            assert store.apply(stream, entry(event)) == "applied"
            verdicts.append(
                {
                    "observation_id": observation["observation_id"],
                    "revision": event.get("correction_revision", 0),
                    "seq": event["seq"],
                    "committed_at": utc_time(_stamp(ingest)),
                    "label": event["label"],
                    "verification_rule_version": event["verification_rule_version"],
                    "test_passed": event["test_passed"],
                    "criteria_passed": event["criteria_passed"],
                    "security_passed": event["security_passed"],
                }
            )

        def observe(group, *, failed=False):
            seq = store.cursor(stream) + 1
            event = {
                **root_event(seq, stream=stream),
                "occurred_at": backdated,
                "label": "failure" if failed else "success",
                "test_passed": not failed,
            }
            row = {
                "observation_id": f"observation_{seq:032x}",
                "group_id": f"group_{group:032x}",
                "decision_at": utc_time(_stamp(ingest)),
                "decision_watermark": seq - 1,
                "task_type": event["task_type"],
                "complexity": event["complexity"],
                "environment": event["environment"],
                "agent_major_version": event["agent_major_version"],
                "strategy_catalog_version": 1,
                "selector_version": event["selector_version"],
                "verification_rule_version": event["verification_rule_version"],
                "strategy_id": event["strategy_id"],
                "strategy_version": event["strategy_version"],
                "latency_ms": event["duration_ms"],
                "cost_microunits": 2,
            }
            observations.append(row)
            origins.append(event)
            record_verdict(row, event)
            return row

        for i in range(20):
            observe(1, failed=i >= 18)
        train_before = utc_time(_stamp(ingest))
        observe(2)
        validation_before = utc_time(_stamp(ingest))
        prior_model = publish_snapshot(writer, [stream], expected_generation=0)

        legitimate = observe(3)
        legitimate.update(_snapshot_fields(prior_model))
        forged_watermark = observe(3)
        forged_watermark.update(
            {
                **_snapshot_fields(prior_model),
                # Old-looking timestamps but the claimed training ingests this
                # very decision's future result, beyond the authenticated cutoff.
                "snapshot_watermark": forged_watermark["decision_watermark"] + 1,
            }
        )
        delayed_publication = observe(3)
        later_model = publish_snapshot(writer, [stream], expected_generation=1)
        delayed_publication.update(_snapshot_fields(later_model))
        assert prior_model.available_at < parse_utc_time(legitimate["decision_at"])
        delayed_cutoff = parse_utc_time(delayed_publication["decision_at"])
        assert later_model.available_at > delayed_cutoff
        assert prior_model.watermarks[0]["seq"] == legitimate["decision_watermark"] == 21
        assert later_model.watermarks[0]["seq"] == store.cursor(stream) == 24
        assert load_active(reader, as_of=delayed_cutoff) is None
        assert load_active(reader) == later_model

        uncorrected = {
            "schema_version": 1,
            "dataset_id": f"dataset_{19:032x}",
            "dataset_revision": 1,
            "parent_manifest_sha256": None,
            "seed": 79,
            "provenance": "deterministic_synthetic_fixture",
            "scope": "offline_synthetic_L0",
            "stream_id": stream,
            "train_before": train_before,
            "validation_before": validation_before,
            "frozen_at": utc_time(_stamp(ingest)),
            "rows": deepcopy(observations),
            "verdicts": deepcopy(verdicts),
        }
        old_bytes, old_hash = freeze_dataset(uncorrected)
        before = parse_dataset(old_bytes, expected_sha256=old_hash)
        before_scores = _holdout(before)

        # Correction of a train label is real and changes the latest aggregate,
        # but arrives after the frozen historical decision and cannot leak back.
        corrected = change(origins[0], 25, 1)
        assert corrected["occurred_at"] == backdated
        record_verdict(observations[0], corrected)
        assert store.apply(stream, entry(corrected)) == "duplicate"
        assert store.cursor(stream) == 25
        assert (
            next(item for item in store.effective(stream) if item["seq"] == 1)["label"] == "failure"
        )
        assert load_active(reader) is None
        corrected_model = publish_snapshot(writer, [stream], expected_generation=2)
        assert corrected_model.learner_version != later_model.learner_version
        assert corrected_model.state_sha256 != later_model.state_sha256
        assert corrected_model.available_at > delayed_cutoff
        assert corrected_model.rows[0].successes == later_model.rows[0].successes - 1
        assert corrected_model.rows[0].trials == later_model.rows[0].trials
        assert load_active(reader) == corrected_model
        assert load_active(reader, as_of=delayed_cutoff) is None
        revised = {
            **uncorrected,
            "dataset_revision": 2,
            "parent_manifest_sha256": old_hash,
            "frozen_at": utc_time(_stamp(ingest)),
            "verdicts": deepcopy(verdicts),
        }
        corrected_bytes, corrected_hash = freeze_dataset(revised)
        successor = parse_dataset(corrected_bytes, expected_sha256=corrected_hash)
        verify_successor(before, successor)

    assert corrected_hash != old_hash and freeze_dataset(uncorrected) == (old_bytes, old_hash)
    assert parse_utc_time(revised["verdicts"][-1]["committed_at"]) > parse_utc_time(
        uncorrected["frozen_at"]
    )
    with pytest.raises(ValueError):
        parse_dataset(old_bytes, expected_sha256=corrected_hash)
    mixed = deepcopy(revised)
    mixed["verdicts"][0].update(label="failure", test_passed=False)
    with pytest.raises(ValueError):
        data, want = freeze_dataset(mixed)
        verify_successor(before, parse_dataset(data, expected_sha256=want))
    impossible = deepcopy(uncorrected)
    impossible["rows"][-1]["decision_watermark"] = 24
    with pytest.raises(ValueError):
        data, want = freeze_dataset(impossible)
        parse_dataset(data, expected_sha256=want)

    # Only the authenticated historical prefix scores. Keep probabilities exact
    # across manifest revisions; a later correction may not revise past predictions.
    correct_forecast = before_scores[legitimate["observation_id"]]
    assert correct_forecast.cutoff_seq == 21
    assert correct_forecast.candidate == pytest.approx(20 / 23)
    for row in (forged_watermark, delayed_publication):
        excluded = before_scores[row["observation_id"]]
        assert excluded.candidate is None
        assert excluded.candidate_reason in {"late_snapshot", "future_watermark"}
    assert _holdout(successor) == before_scores
    record_property("decision_watermark", correct_forecast.cutoff_seq)
    record_property("postdecision_snapshot_learner_watermark", later_model.watermarks[0]["seq"])
    record_property("corrected_learner_watermark", corrected_model.watermarks[0]["seq"])
    record_property("late_or_untrusted_forecasts_excluded", 2)
    record_property("old_frozen_manifest_sha256", old_hash)
    record_property("successor_frozen_manifest_sha256", corrected_hash)
