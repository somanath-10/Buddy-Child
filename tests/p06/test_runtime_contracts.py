import json
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from conftest import ROOT
from jsonschema import Draft202012Validator, FormatChecker

from buddy.capability_registry import (
    REGISTRY,
    RUNTIME_REGISTRY,
    CapabilityRejected,
    select_capability,
)
from buddy.plans.validation import (
    PlanContext,
    PlanProposal,
    PlanRejected,
    canonical_json,
    runtime_spec,
    validate_plan,
)
from common import runtime_fixture as fixture
from integrations.model_providers.planning_fixture import plan_fixture

pytestmark = [pytest.mark.unit, pytest.mark.contract, pytest.mark.security]


def proposal(context):
    return plan_fixture(
        canonical_json(
            {
                "goal_id": str(context.goal_id),
                "target_ref": context.target_ref,
                "revision": context.revision,
                "scope_digest": context.scope_digest,
                "registry_manifest_id": context.registry_manifest_id,
                "strategy_catalog_version": context.strategy_catalog_version,
                "criteria_version": context.criteria_version,
                "required_predicates": context.required_predicates,
            }
        )
    )


def dispatch(index=0):
    project = uuid4()
    context = PlanContext(uuid4(), 1, f"fixture:{project}", ("tests_pass",))
    plan = validate_plan(proposal(context), context)
    return dict(
        context=context,
        project_id=project,
        task=PlanProposal.model_validate_json(plan.canonical).tasks[index],
        selection=plan.selections[index],
        attempt_id=uuid4(),
        task_version=3,
        fence=2,
        deadline=datetime.now(UTC) + timedelta(seconds=20),
        image_digest="b" * 64,
        patch_digest=None if index == 0 else fixture.PATCH_DIGEST,
    )


def example_report(spec):
    # Demonstrates the closed message format, not a real verified result.
    return fixture.SandboxReport(
        input_digest=fixture.INPUT_DIGEST,
        output_digest=fixture.OUTPUT_DIGEST,
        patch_digest=fixture.PATCH_DIGEST,
        image_digest=spec.image_digest,
        environment_digest=spec.environment_digest,
        spec_digest=spec.digest,
        baseline_exit_code=1,
        post_exit_code=0,
        patch=fixture.PATCH_BYTES,
    )


@pytest.mark.gate("P06-T01")
@pytest.mark.gate("P06-T10")
def test_legacy_plans_keep_their_registry_and_cannot_be_issued_as_runtime_tasks():
    args = dispatch()
    context = args["context"]
    historical = PlanContext(context.goal_id, 1, context.target_ref)
    legacy = validate_plan(proposal(historical), historical)
    assert historical.registry_manifest_id == "registry_v1"
    assert legacy.order == ("inspect", "verify")
    assert REGISTRY["builder.patch"].agent_version == "builder_v1"
    assert context.registry_manifest_id == fixture.REGISTRY_ID
    assert validate_plan(proposal(context), context).order == ("patch", "verify")
    assert not RUNTIME_REGISTRY["builder.patch"].read_only
    with pytest.raises(PlanRejected):
        runtime_spec(**{**args, "context": historical})
    with pytest.raises(PlanRejected):
        validate_plan(proposal(context), historical)
    for incompatible in (
        replace(context, required_predicates=("tests_pass", "manifest_present")),
        replace(context, required_predicates=("tests_pass", "tests_pass")),
        replace(context, target_ref="arbitrary"),
        replace(context, registry_manifest_id="registry_v1"),
        replace(context, criteria_version=2),
    ):
        with pytest.raises(PlanRejected):
            validate_plan(proposal(incompatible), incompatible)


@pytest.mark.gate("P06-T09")
@pytest.mark.parametrize(
    ("index", "mutations"),
    [
        (0, {"timeout_seconds": 13}),
        (0, {"task_type": "patch_preparation"}),
        (0, {"task_id": "inspect"}),
        (0, {"input_refs": []}),
        (1, {"required": False}),
        (1, {"depends_on": []}),
        (1, {"input_refs": ["tests_ref"]}),
        (1, {"strategy_proposal": "baseline_first"}),
        (1, {"capability_id": "builder.patch"}),
    ],
)
def test_closed_dag_rejects_modified_model_plan(index, mutations):
    context = dispatch()["context"]
    payload = proposal(context)
    payload["tasks"][index].update(mutations)
    with pytest.raises(PlanRejected):
        validate_plan(payload, context)


@pytest.mark.gate("P06-T02")
@pytest.mark.gate("P06-T10")
def test_reviewer_cannot_gain_builder_tools_version_or_turns():
    def select(**options):
        return select_capability(
            "reviewer.verify",
            "regression_test",
            "test_first",
            12,
            registry_manifest_id=fixture.REGISTRY_ID,
            **options,
        )

    assert select().read_only
    for bad in (
        {"write_requested": True},
        {"requested_tool_ids": frozenset({"apply_patch"})},
        {"requested_tool_ids": frozenset({"unknown"})},
        {"agent_version": "builder_v2"},
        {"agent_version": "reviewer_v1"},
        {"requested_turns": 4},
    ):
        with pytest.raises(CapabilityRejected):
            select(**bad)


@pytest.mark.gate("P06-T09")
@pytest.mark.parametrize("index", [0, 1])
def test_persisted_spec_roundtrip_and_metadata_only_contracts(index):
    spec = runtime_spec(**dispatch(index))
    parsed = fixture.RunTaskSpec.from_wire(json.loads(canonical_json(spec.to_wire())))
    assert parsed == spec and parsed.digest == spec.digest
    with pytest.raises(FrozenInstanceError):
        parsed.fence = 5
    result = fixture.RunResult(spec, example_report(spec), spec.max_turns)
    for name, view in (("run-spec", spec.to_contract()), ("run-result", result.to_contract())):
        schema = json.loads((ROOT / "contracts" / f"{name}.schema.json").read_text())
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(view)
        assert "patch" not in view and "verified" not in view
    with pytest.raises(ValueError):
        fixture.RunTaskSpec.from_wire(spec.to_contract())


@pytest.mark.gate("P06-T09")
def test_dispatch_requires_project_patch_and_trusted_selection_binding():
    args = dispatch(1)
    for mutation in (
        {"project_id": uuid4()},
        {"selection": replace(args["selection"], selection_id=uuid4())},
        {"selection": replace(args["selection"], strategy_version=2)},
        {"patch_digest": None},
        {"patch_digest": "f" * 64},
        {"image_digest": "latest"},
    ):
        with pytest.raises(PlanRejected):
            runtime_spec(**{**args, **mutation})


@pytest.mark.gate("P06-T09")
@pytest.mark.gate("P06-T05")
def test_injected_or_malformed_runtime_pins_never_parse():
    wire = runtime_spec(**dispatch(1)).to_wire()
    for bad in (
        {"fence": True},
        {"deadline": "2026-12-17"},
        {"task_version": 0},
        {"selection_id": str(uuid4())},
        {"agent_version": "builder_v2"},
        {"strategy_version": True},
        {"scope_digest": "a" * 64},
        {"tool_manifest_digest": "a" * 64},
        {"input_digest": "a" * 64},
        {"environment_digest": "a" * 64},
        {"allowed_tool_ids": list(fixture.BUILDER_TOOLS)},
        {"timeout_seconds": 13},
        {"output_max_bytes": 1_000_000},
        {"memory_mib": 129},
        {"cpu_millis": 501},
        {"disk_mib": 17},
        {"pids_limit": 33},
        {"command": []},
    ):
        with pytest.raises(ValueError):
            fixture.RunTaskSpec.from_wire(wire | bad)


@pytest.mark.gate("P06-T06")
@pytest.mark.gate("P06-T09")
def test_stale_or_fabricated_result_cannot_assert_outcome_or_external_action():
    spec = runtime_spec(**dispatch())
    report = example_report(spec)
    result = fixture.RunResult(spec, report, spec.max_turns)
    for mutation in (
        {"status": "verified"},
        {"turns": spec.max_turns + 1},
        {"proposed_action_refs": ("publish",)},
        {"spec": replace(spec, fence=spec.fence + 1)},
        {"spec": replace(spec, attempt_id=uuid4())},
        {"report": replace(report, spec_digest="c" * 64)},
        {"report": replace(report, patch=b"not the approved patch")},
        {"report": replace(report, baseline_exit_code=0)},
        {"report": replace(report, post_exit_code=False)},
        {"report": replace(report, post_exit_code=1)},
        {"report": replace(report, image_digest="d" * 64)},
    ):
        with pytest.raises(ValueError):
            replace(result, **mutation).validate(spec)
