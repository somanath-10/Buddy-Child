"""Pure negative probes; database/dispatch zero-write assertions live in P05 integration tests."""

import json
from uuid import UUID

import pytest
from conftest import ROOT
from pydantic import ValidationError

from buddy.policy.canonical import Action, Binding, action_hash, canonical_bytes, parse_action
from buddy.policy.engine import (
    InternalRead,
    Outcome,
    PolicyContext,
    evaluate,
    fixture_action_id,
    resolve_fixture_target,
)

pytestmark = [pytest.mark.security, pytest.mark.unit]
CONTRACTS = ROOT / "contracts"


@pytest.fixture
def action() -> Action:
    return parse_action((CONTRACTS / "action.example.json").read_bytes())


@pytest.fixture
def context(action: Action) -> PolicyContext:
    return PolicyContext(
        **action.model_dump(include=set(Binding.model_fields)),
        policy_version=1,
        enabled=True,
        kill_switch=False,
        goal_active=True,
        constraints_ok=True,
        target_id=action.payload.target_id,
        allowed_targets=frozenset({action.payload.target_id}),
        artifact_sha256=action.payload.artifact_sha256,
        max_attempts=2,
        budget_available=True,
    )


@pytest.mark.gate("P05-T09")
@pytest.mark.contract
def test_p05_t09_cross_language_vectors(action, record_property):
    # Independently derived with ECMAScript recursive Object.keys(...).sort(),
    # JSON.stringify for primitives and Node createHash('sha256') on UTF-8.
    digest = "1d1bcb7c45103fef493989ce30af48cda6336bba5097250903311b9063545b2a"
    expected = (
        '{"action_id":"action_demo_01","actor_scope_id":"scope_fixture","goal_id":"goal_demo",'
        '"payload":{"artifact_sha256":"' + "a" * 64 + '","operation":"fake_publish",'
        '"target_id":"fixture_target"},"plan_revision":1,"project_id":"project_fixture",'
        '"schema_version":2,"task_id":"publish"}'
    )
    approval = json.loads((CONTRACTS / "action-approval.example.json").read_bytes())
    assert canonical_bytes(action) == expected.encode()
    assert action_hash(action) == digest == approval["action_hash"]
    assert parse_action(expected.replace("action_demo", r"act\u0069on_demo")) == action
    assert action_hash(parse_action(dict(reversed(action.model_dump().items())))) == digest
    boundary = action.model_dump()
    boundary.update(plan_revision=3, action_id="A_.:-Z9")
    boundary["payload"].update(target_id="Z" * 100, artifact_sha256="0123456789abcdef" * 4)
    assert action_hash(parse_action(boundary)) == (
        "1f288f9b02c71df3d0e7e51c414091b5ca016070e757ab702b05f4686485f66a"
    )
    record_property("fixture_hash", digest)
    record_property("independent_vectors", 2)


@pytest.mark.gate("P05-T09")
@pytest.mark.contract
def test_p05_t09_no_ambiguous_values_or_extra_fields(action):
    wire = canonical_bytes(action)
    for bad in (
        wire.replace(b'"payload":', b'"payload":null,"payload":'),
        wire.replace(b'"target_id":', b'"target_id":"fixture_target","target\\u005fid":'),
        wire.replace(b'"schema_version":2', b'"schema_version":2e0'),
        wire.replace(b'"plan_revision":1', b'"plan_revision":1.0'),
        wire.replace(b'"plan_revision":1', b'"plan_revision":NaN'),
        wire.replace(b'"plan_revision":1', b'"plan_revision":Infinity'),
        wire.replace(b'"plan_revision":1', b'"plan_revision":-Infinity'),
        wire + b"\xff",
        wire + b"{}",
        b"\xef\xbb\xbf" + wire,
        b" " * 8192 + wire,
        b"[" * 2200,
    ):
        with pytest.raises(ValueError):
            parse_action(bad)
    for field, values in {
        "schema_version": (True, 2.0, "2", 1, 3, None),
        "plan_revision": (True, False, "1", 1.0, 0, 4, -1, 2**64, None),
        "goal_id": ("", "é", "a\n", "a ", "../a", "x" * 101),
        "unexpected": ("ok",),
    }.items():
        for bad in values:
            with pytest.raises(ValueError):
                parse_action({**action.model_dump(), field: bad})
    for field, value in (
        ("target_id", "host/path"),
        ("target_id", "foo\n"),
        ("target_id", "á"),
        ("artifact_sha256", "B" * 64),
        ("artifact_sha256", "0" * 63),
        ("title", "unexpected"),
    ):
        data = action.model_dump()
        data["payload"][field] = value
        with pytest.raises(ValueError):
            parse_action(data)
    with pytest.raises(ValidationError):
        action.project_id = "other"
    with pytest.raises(ValidationError):
        action.payload.target_id = "other"
    with pytest.raises(ValueError):
        canonical_bytes(action.model_copy(update={"plan_revision": True}))


@pytest.mark.gate("P05-T03")
@pytest.mark.gate("P05-T09")
def test_p05_t03_every_mutable_input_changes_identity_and_loses_authority(action, context):
    for key in Binding.model_fields:
        changed = action.model_copy(update={key: 2 if key == "plan_revision" else "other"})
        assert action_hash(changed) != action_hash(action)
        assert evaluate(changed, context).outcome is Outcome.DENY
    for field, value in (("target_id", "other"), ("artifact_sha256", "b" * 64)):
        modified = action.payload.model_copy(update={field: value})
        changed = action.model_copy(update={"payload": modified})
        assert action_hash(changed) != action_hash(action)
        assert evaluate(changed, context).outcome is Outcome.DENY
    with pytest.raises(ValueError):
        action_hash(
            action.model_copy(update={"payload": action.payload.model_copy(update={"title": "x"})})
        )


@pytest.mark.gate("P05-T01")
def test_p05_t01_no_deploy_merge_delete_credential_or_unknown_operation(action, context):
    for operation in (
        "deploy",
        "delete",
        "merge",
        "credential.read",
        "github.publish_branch",
        "unknown",
        "github.create_pull_request",
        "internal.read",
        "FAKE_PUBLISH",
        "fake_publish ",
    ):
        data = action.model_dump()
        data["payload"]["operation"] = operation
        with pytest.raises(ValueError):
            parse_action(data)
        decision = evaluate(data, context)
        assert decision.outcome is Outcome.DENY
        if operation in {"deploy", "delete", "merge", "credential.read"}:
            assert decision.reason == "forbidden_operation"
        invalid = action.payload.model_copy(update={"operation": operation})
        assert (
            evaluate(action.model_copy(update={"payload": invalid}), context).outcome
            is Outcome.DENY
        )


@pytest.mark.gate("P05-T01")
@pytest.mark.gate("P05-T12")
def test_p05_t01_fail_closed_on_changed_current_authority(action, context):
    assert evaluate(action, None).outcome is Outcome.DENY
    for field, value in (
        ("enabled", False),
        ("kill_switch", True),
        ("goal_active", False),
        ("constraints_ok", False),
        ("allowed_targets", frozenset({"unrelated"})),
        ("target_id", None),
        ("artifact_sha256", None),
        ("max_attempts", 0),
        ("max_attempts", True),
        ("budget_available", False),
        ("policy_version", 0),
        ("policy_version", 10001),
        ("kill_switch", 0),
    ):
        altered = context.model_copy(update={field: value})
        assert evaluate(action, altered).outcome is Outcome.DENY, field
    for invalid in (0, 2, None, True, 1.0, "1"):
        assert evaluate(action, context, policy_version=invalid).outcome is Outcome.DENY
    answer = json.loads((CONTRACTS / "owner-answer.example.json").read_bytes())
    assert evaluate(answer, context).outcome is Outcome.DENY


@pytest.mark.gate("P05-T08")
def test_p05_t08_only_typed_internal_read_can_allow(action, context):
    read = InternalRead(
        **action.model_dump(include=set(Binding.model_fields)), operation="internal.read"
    )
    assert evaluate(read, context).outcome is Outcome.ALLOW
    assert evaluate(read.model_dump(), context).outcome is Outcome.DENY
    assert (
        evaluate(read.model_copy(update={"payload": action.payload}), context).outcome
        is Outcome.DENY
    )
    assert (
        evaluate(read.model_copy(update={"actor_scope_id": "other"}), context).outcome
        is Outcome.DENY
    )
    with pytest.raises(ValueError):
        parse_action(read)
    assert evaluate(action, context).outcome is Outcome.NEEDS_APPROVAL
    assert evaluate(action, context, policy_version=1) == evaluate(action, context)


@pytest.mark.gate("P05-T11")
def test_p05_t11_goal_ids_do_not_split_alias_resource_claims():
    a = UUID(int=1)
    assert fixture_action_id(a, 1) == fixture_action_id(a, 1)
    assert fixture_action_id(a, 1) != fixture_action_id(a, 2)
    assert fixture_action_id(a, 1) != fixture_action_id(UUID(int=2), 1)
    assert (
        resolve_fixture_target("demo-a", "DEMO")
        == resolve_fixture_target("demo-a", "Demo-A")
        == "demo-a"
    )
    assert resolve_fixture_target("demo-b", "demo") == "demo-b"
    for foreign in ("demo-b", "demo-a ", "../demo-a", "unsupported", "", None):
        assert resolve_fixture_target("demo-a", foreign) is None
    assert resolve_fixture_target("unknown", "demo") is None
