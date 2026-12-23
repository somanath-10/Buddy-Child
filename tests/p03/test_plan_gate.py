import copy
import json
from dataclasses import replace
from uuid import uuid4

import pytest
from conftest import ROOT

from buddy.plans.validation import PlanContext, PlanRejected, validate_plan

pytestmark = pytest.mark.unit


def proposal():
    context = PlanContext(uuid4(), 1, "fixture_repo")
    payload = json.loads((ROOT / "contracts/plan.example.json").read_text())
    payload.update(goal_id=str(context.goal_id), scope_digest=context.scope_digest)
    return context, payload


@pytest.mark.gate("P03-T01")
def test_validated_dag_deterministically_orders_parallel_siblings_and_copies_payload():
    context, payload = proposal()
    sibling = copy.deepcopy(payload["tasks"][0])
    # The sibling is required: a required task may not depend on an optional
    # one (see test_required_task_cannot_depend_on_optional_task).
    sibling.update(task_id="baseline", required=True)
    payload["tasks"].append(sibling)
    payload["tasks"][1]["depends_on"].append("baseline")
    validated = validate_plan(payload, context)
    assert validated.order == ("baseline", "inspect", "verify")
    assert validate_plan(payload, context).plan_hash == validated.plan_hash
    watered = validated.payload
    watered["tasks"].clear()
    assert len(validated.payload["tasks"]) == 3


@pytest.mark.gate("P03-T02")
def test_required_task_cannot_depend_on_optional_task():
    """A failed optional parent would block its required child and fail the goal."""
    context, payload = proposal()
    optional = copy.deepcopy(payload["tasks"][0])
    optional.update(task_id="optional", required=False)
    payload["tasks"].append(optional)
    payload["tasks"][1]["depends_on"].append("optional")
    with pytest.raises(PlanRejected, match="PLAN_OPTIONAL_DEPENDENCY"):
        validate_plan(payload, context)
    # A plan that was already ACTIVE before this rule keeps its accepted shape.
    assert validate_plan(payload, context, stored=True).order[-1] == "verify"
    # An optional child of an optional parent, or of a required one, stays valid.
    payload["tasks"][1]["depends_on"].remove("optional")
    child = copy.deepcopy(optional)
    child.update(task_id="optional_child", depends_on=["optional", "inspect"])
    payload["tasks"].append(child)
    assert validate_plan(payload, context).order[-1] == "verify"


@pytest.mark.gate("P03-T02")
@pytest.mark.gate("P03-T08")
@pytest.mark.parametrize(
    "problem",
    ["cycle", "self", "missing", "duplicate_edge", "duplicate_task", "size", "predicate"],
)
def test_bad_plan_semantics_never_return_selectable_tasks(problem):
    context, payload = proposal()
    tasks = payload["tasks"]
    if problem == "cycle":
        tasks[0]["depends_on"] = ["verify"]
    elif problem == "self":
        tasks[0]["depends_on"] = ["inspect"]
    elif problem == "missing":
        tasks[1]["depends_on"] = ["unavailable"]
    elif problem == "duplicate_edge":
        tasks[1]["depends_on"] = ["inspect", "inspect"]
    elif problem == "duplicate_task":
        tasks[1]["task_id"] = "inspect"
    elif problem == "size":
        tasks.extend(copy.deepcopy(tasks[0]) for _ in range(29))
    elif problem == "predicate":
        tasks[0]["success_criteria"][0]["predicate_id"] = "unsupported_fixture_predicate"
    with pytest.raises(PlanRejected):
        validate_plan(payload, context)


@pytest.mark.gate("P03-T06")
def test_typed_plan_rejects_valid_shape_out_of_scope_reference_and_protected_step():
    context, payload = proposal()
    wrong_target = copy.deepcopy(payload)
    wrong_target["tasks"][0]["input_refs"] = ["other_project_repo"]
    with pytest.raises(PlanRejected):
        validate_plan(wrong_target, context)
    protected = copy.deepcopy(payload)
    protected["tasks"][1]["success_criteria"][0]["predicate_id"] = "protected_receipt_verified"
    with pytest.raises(PlanRejected):
        validate_plan(protected, context)


@pytest.mark.gate("P03-T08")
def test_trusted_strategy_pins_and_logical_work_identity():
    context, payload = proposal()
    first = validate_plan(payload, context)
    again = validate_plan(copy.deepcopy(payload), context)
    assert [s.logical_work_id for s in first.selections] == [
        s.logical_work_id for s in again.selections
    ]
    assert {s.strategy_id for s in first.selections} == {"inspect_first", "test_first"}
    for key, value in (
        ("strategy_catalog_version", 99),
        ("registry_manifest_id", "wrong_manifest"),
    ):
        with pytest.raises(PlanRejected):
            validate_plan({**payload, key: value}, context)
    for strategy in ("test_first", "unknown_strategy"):
        incompatible = copy.deepcopy(payload)
        incompatible["tasks"][0]["strategy_proposal"] = strategy
        with pytest.raises(PlanRejected):
            validate_plan(incompatible, context)


@pytest.mark.gate("P03-T08")
@pytest.mark.gate("P03-T09")
def test_new_material_revision_gets_distinct_logical_work_ids_and_old_snapshot_unchanged():
    context, payload = proposal()
    first = validate_plan(payload, context)
    new = replace(context, revision=2)
    revised = copy.deepcopy(payload)
    revised["revision"] = 2
    revised["tasks"][1]["timeout_seconds"] += 1
    result = validate_plan(revised, new)
    assert result.plan_hash != first.plan_hash
    assert {s.logical_work_id for s in first.selections}.isdisjoint(
        s.logical_work_id for s in result.selections
    )
    assert first.payload["revision"] == 1 and result.payload["revision"] == 2
    with pytest.raises(PlanRejected, match="PLAN_SCOPE_MISMATCH"):
        validate_plan(first.payload, new)


@pytest.mark.gate("P03-T05")
def test_model_cannot_select_write_task_type_for_read_only_reviewer():
    context, payload = proposal()
    payload["tasks"][1]["task_type"] = "patch_preparation"
    with pytest.raises(PlanRejected):
        validate_plan(payload, context)
