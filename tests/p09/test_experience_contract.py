"""Contract gates for sanitized experience data before it reaches either database."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from buddy.learning_boundary.scrubber import scrub_outcome
from common.experience import (
    MAX_SEQ,
    canonical,
    digest,
    validate_ack,
    validate_entry,
    validate_event,
    validate_page,
    validate_page_shape,
    validate_pull,
)
from common.strict_json import decode_json

pytestmark = [pytest.mark.gate("P09-T04"), pytest.mark.unit, pytest.mark.contract]
_CONTRACTS = Path(__file__).parents[2] / "contracts"
_STREAM = "stream_" + "a" * 32
_EVENT = "event_" + "b" * 32
_OUTCOME = "outcome_" + "c" * 32
_SECRET = "fake-sensitive-fixture-for-rejection"


@pytest.fixture
def verified():
    payload = json.loads((_CONTRACTS / "experience.example.json").read_bytes())
    return {**payload, "stream_id": _STREAM, "event_id": _EVENT, "outcome_opaque_id": _OUTCOME}


def entry(event):
    return {"seq": event["seq"], "event": event, "digest": digest(event)}


def page(events):
    return {
        "schema_version": 2,
        "stream_id": _STREAM,
        "after_seq": 0,
        "events": events,
        "high_watermark": len(events),
        "next_after_seq": len(events),
        "has_more": False,
    }


def test_canonical_wire_documents_follow_the_pinned_schemas(verified):
    correction = {
        "schema_version": 2,
        "stream_id": _STREAM,
        "event_id": "event_" + "d" * 32,
        "seq": 2,
        "occurred_at": verified["occurred_at"],
        "outcome_opaque_id": _OUTCOME,
        "event_type": "correction",
        "original_event_id": _EVENT,
        "correction_revision": 1,
        "reason": "verified_regression",
        "verification_rule_version": 1,
        "label": "failure",
        "test_passed": False,
        "criteria_passed": True,
        "security_passed": True,
    }
    tombstone = {
        **{
            key: correction[key]
            for key in (
                "schema_version",
                "stream_id",
                "occurred_at",
                "outcome_opaque_id",
                "original_event_id",
            )
        },
        "event_type": "tombstone",
        "event_id": "event_" + "e" * 32,
        "seq": 3,
        "correction_revision": 2,
        "reason": "authorized_deletion",
    }
    envelopes = [entry(event) for event in (verified, correction, tombstone)]
    ack = {
        "schema_version": 2,
        "stream_id": _STREAM,
        "consumer_id": "fixture-learner",
        "through_seq": 3,
        "last_event_id": tombstone["event_id"],
        "last_event_digest": digest(tombstone),
    }
    pull = {"schema_version": 2, "stream_id": _STREAM, "after_seq": 0, "limit": 100}
    assert canonical(verified) == scrub_outcome(verified)
    assert canonical(dict(reversed(list(verified.items())))) == scrub_outcome(verified)
    assert [validate_entry(row) for row in envelopes] == envelopes
    for kind, input_, validated in (
        ("experience", verified, validate_event(verified)),
        ("experience", correction, validate_event(correction)),
        ("experience", tombstone, validate_event(tombstone)),
        ("feed-ack", ack, validate_ack(ack)),
        ("feed-pull-request", pull, validate_pull(pull)),
        ("feed-page", page(envelopes), validate_page(page(envelopes))),
    ):
        assert validated == input_
        schema = json.loads((_CONTRACTS / f"{kind}.schema.json").read_bytes())
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(validated)


@pytest.mark.parametrize(
    "edits",
    [
        {"schema_version": 3},
        {"schema_version": 2.0},
        {"seq": True},
        {"seq": MAX_SEQ + 1},
        {"duration_ms": float("nan")},
        {"occurred_at": "2026-02-31T01:00:00Z"},
        {"strategy_id": _SECRET},
        {"repo_path": _SECRET},
        {"label": "success", "test_passed": False},
        {"label": "failure", "test_passed": None},
        {"event_id": _SECRET},
        {"security_passed": 1},
    ],
)
def test_scrub_rejects_invalid_values_without_sensitive_error(verified, edits, caplog):
    mutant = {**verified, **edits}
    with pytest.raises(ValueError, match="^EXPERIENCE_CONTRACT_INVALID$") as caught:
        scrub_outcome(mutant)
    assert _SECRET not in str(caught.value) and _SECRET not in caplog.text


def test_bad_envelopes_are_not_silently_accepted(verified):
    row = entry(verified)
    bad_hash = {**row, "digest": "0" * 64}
    bad_page = page([{**row, "seq": 2}])
    assert validate_page_shape(bad_page) == bad_page
    with pytest.raises(ValueError):
        validate_page(bad_page)
    with pytest.raises(ValueError):
        validate_entry(bad_hash)
    with pytest.raises(ValueError, match="duplicate JSON key"):
        decode_json(b'{"event_id":"first", "event_id":"second"}')
    with pytest.raises(ValueError):
        validate_pull({"schema_version": 2, "stream_id": _STREAM, "after_seq": 0, "limit": 101})
    with pytest.raises(ValueError):
        validate_page({**page([row]), "has_more": True})


@pytest.mark.parametrize("literal", [b"1e309", b"-1e309", b"Infinity", b"-Infinity", b"NaN"])
def test_strict_json_rejects_nonfinite_numbers_before_schema_validation(literal):
    raw = b'{"events":[{"duration_ms":' + literal + b"}]}"
    with pytest.raises(ValueError, match="^non-finite JSON number$"):
        decode_json(raw)


def test_strict_json_preserves_finite_wire_numbers_and_text():
    raw = b'[1.7976931348623157e308,-1.7976931348623157e308,1.25e-2,12,"1e309"]'
    assert decode_json(raw) == [
        1.7976931348623157e308,
        -1.7976931348623157e308,
        0.0125,
        12,
        "1e309",
    ]
