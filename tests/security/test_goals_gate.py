import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from conftest import ROOT
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from test_conversation_gate import decision, draft, make_phase, response_ok, suggestion

from buddy.gateway.app import create_app
from buddy.model_gateway.ports import Completion
from buddy.model_gateway.service import ModelGateway
from buddy.plans.repository import PlanRepository
from buddy.plans.service import Planner
from buddy.plans.validation import PlanContext, PlanRejected, ValidatedPlan, validate_plan

pytestmark = [pytest.mark.integration, pytest.mark.security]


@pytest.fixture
def phase(upgraded):
    return make_phase(upgraded, "0004_goals_planning")


@pytest.fixture
def client(phase):
    with TestClient(create_app(phase.settings, phase.gateway, fixture_surface="p03")) as client:
        yield client


def commit(client, phase, draft_id, key, *, version=1, owner="a", project=None):
    return client.post(
        "/api/v1/goals",
        headers={**phase.auth(owner), "Idempotency-Key": key},
        json={
            "project_id": str(project or phase.a),
            "draft_id": str(draft_id),
            "expected_version": version,
        },
    )


def committed(response):
    assert response.status_code == 202, response.text
    return response.json()["goal_id"]


def assert_no_execution(phase):
    assert phase.query("SELECT count(*) FROM workflow_bridge.command_outbox") == [(0,)]
    assert not phase.query("""
        SELECT tablename FROM pg_tables
        WHERE tablename IN ('action_ledger', 'tool_calls', 'workflow_runs')
        """)


@pytest.mark.gate("P03-T03")
def test_concurrent_same_key_commit_and_changed_request(client, phase):
    d = response_ok(draft(client, phase))
    second = response_ok(draft(client, phase, "Review my demo repo, do not deploy."))
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(
            pool.map(lambda _: commit(client, phase, d["id"], key, version=d["version"]), range(2))
        )
    goal_a, goal_b = map(committed, outcomes)
    assert goal_a == goal_b
    assert committed(commit(client, phase, d["id"], key, version=d["version"])) == goal_a
    assert commit(client, phase, second["id"], key, version=second["version"]).status_code == 409
    assert phase.query("SELECT count(*) FROM goals.goals") == [(1,)]
    resource = f"/api/v1/goals/{goal_a}"
    right = {"headers": phase.auth("a"), "params": {"project_id": str(phase.a)}}
    before = response_ok(client.get(resource, **right))
    assert before["draft_version"] == d["version"]
    assert before["constraints"]["deploy"] is False
    assert before["status"] == "COMMITTED"
    edit_after_commit = client.patch(
        f"/api/v1/intent-drafts/{d['id']}",
        json={"expected_version": d["version"], "intent": "clarify"},
        **right,
    )
    assert edit_after_commit.status_code == 409
    draft_after = response_ok(client.get(f"/api/v1/intent-drafts/{d['id']}", **right))
    assert draft_after["status"] == "COMMITTED"
    assert draft_after["version"] == d["version"] + 1
    assert response_ok(client.get(resource, **right)) == before
    assert client.get("/api/v1/goals", **right).json()["items"]
    for project in (phase.a, phase.b):
        wrong = {"headers": phase.auth("b"), "params": {"project_id": str(project)}}
        assert client.get(resource, **wrong).status_code == 404
    assert_no_execution(phase)


@pytest.mark.gate("P03-T04")
def test_stale_owner_draft_version_rejected(client, phase):
    d = response_ok(draft(client, phase))
    resp = commit(client, phase, d["id"], str(uuid4()), version=d["version"] + 1)
    assert resp.status_code == 409
    assert phase.query("SELECT count(*) FROM goals.goals") == [(0,)]
    assert_no_execution(phase)


@pytest.mark.gate("P03-T07")
def test_suggestion_lineage_only_commits_when_owner_requests(client, phase):
    source = suggestion(client, phase, "Review local demo repository.")
    d_id = response_ok(
        decision(
            client,
            phase,
            source["id"],
            str(uuid4()),
            version=source["version"],
        )
    )["draft_id"]
    found = response_ok(
        client.get(
            f"/api/v1/intent-drafts/{d_id}",
            params={"project_id": str(phase.a)},
            headers=phase.auth("a"),
        )
    )
    assert found["source_suggestion_id"] == source["id"]
    found = response_ok(
        client.patch(
            f"/api/v1/intent-drafts/{d_id}",
            params={"project_id": str(phase.a)},
            headers=phase.auth("a"),
            json={
                "expected_version": found["version"],
                "intent": "review_repository",
                "target": "demo",
                "criteria": ["Review the scoped repository"],
            },
        )
    )
    assert phase.query("SELECT count(*) FROM goals.goals") == [(0,)]
    assert (
        commit(client, phase, d_id, str(uuid4()), owner="b", version=found["version"]).status_code
        == 404
    )
    key = str(uuid4())
    first = committed(commit(client, phase, d_id, key, version=found["version"]))
    assert committed(commit(client, phase, d_id, key, version=found["version"])) == first
    assert phase.query("SELECT draft_id, source_suggestion_id, source_ref FROM goals.goals") == [
        (UUID(d_id), UUID(source["id"]), UUID(found["source_ref"]))
    ]
    assert_no_execution(phase)

    request = {"headers": phase.auth("a"), "params": {"project_id": str(phase.a)}}
    planned = response_ok(client.post(f"/api/v1/goals/{first}/plan", **request))
    assert planned["status"] == "VALIDATED"
    task_page = response_ok(client.get(f"/api/v1/goals/{first}/tasks", **request))
    assert task_page["items"]
    assert task_page["plan_hash"] == planned["plan_hash"]
    lineage = phase.query(
        """
        SELECT g.source_suggestion_id, g.source_ref
        FROM tasks.tasks t JOIN goals.goals g ON (g.id, g.project_id) = (t.goal_id, t.project_id)
        WHERE g.id=%s
        """,
        (first,),
    )
    assert lineage == [(UUID(source["id"]), UUID(found["source_ref"]))] * len(task_page["items"])
    assert_no_execution(phase)


@pytest.mark.gate("P03-T01")
@pytest.mark.gate("P03-T09")
@pytest.mark.gate("P03-T08")
def test_plan_route_replay_does_not_mutate_validated_revision_or_execute(client, phase):
    d = response_ok(draft(client, phase))
    goal = committed(commit(client, phase, d["id"], str(uuid4()), version=d["version"]))
    request = {"headers": phase.auth("a"), "params": {"project_id": str(phase.a)}}
    route = f"/api/v1/goals/{goal}/plan"
    first = response_ok(client.post(route, **request))
    assert first["revision"] == 1 and first["status"] == "VALIDATED"
    assert response_ok(client.post(route, **request)) == first
    tasks = response_ok(client.get(f"/api/v1/goals/{goal}/tasks", **request))
    assert tasks["plan_revision"] == 1
    assert tasks["plan_hash"] == first["plan_hash"]
    assert len(tasks["items"]) >= 2
    assert phase.query(
        "SELECT revision, status, plan_hash FROM plans.plan_revisions WHERE goal_id=%s",
        (goal,),
    ) == [(1, "VALIDATED", first["plan_hash"])]
    assert phase.query("""
        SELECT has_table_privilege('buddy_gateway','plans.plan_revisions','UPDATE'),
               has_table_privilege('buddy_gateway','tasks.tasks','UPDATE')
        """) == [(False, False)]
    pins = phase.query(
        """
        SELECT s.capability_id, s.agent_version, s.agent_major_version, s.strategy_version,
               s.selector_version, s.registry_manifest_id, s.strategy_catalog_version,
               s.verification_rule_version, s.environment, s.logical_work_id, g.actor_id,
               s.scope_digest, s.criteria_version, s.selection_id
        FROM tasks.strategy_selections s JOIN goals.goals g
             ON (s.goal_id, s.project_id) = (g.id, g.project_id)
        WHERE s.goal_id=%s AND s.revision=1
        """,
        (goal,),
    )
    assert len(pins) == len(tasks["items"])
    owner = response_ok(client.get("/api/v1/me", headers=phase.auth("a")))["actor_id"]
    for pin in pins:
        assert pin[1] == ("reviewer_v1" if pin[0].startswith("reviewer.") else "builder_v1")
        assert pin[2:9] == (1, 1, 1, "registry_v1", 1, 1, "synthetic")
        assert isinstance(pin[9], UUID) and str(pin[10]) == owner
        assert pin[11] == first["payload"]["scope_digest"] and pin[12] == 1
        assert isinstance(pin[13], UUID)
    assert len({pin[9] for pin in pins}) == len(pins)
    assert phase.query("""
        SELECT tableowner FROM pg_tables
        WHERE schemaname='tasks' AND tablename='strategy_selections'
        """) == [("buddy_tasks_owner",)]
    revised = first["payload"]
    revised["revision"] = 2
    revised["tasks"][0]["timeout_seconds"] += 1
    trusted = validate_plan(revised, PlanContext(UUID(goal), 2, f"fixture:{phase.a}"))

    async def store(published: ValidatedPlan):
        engine = create_async_engine(phase.gateway.url())
        try:
            async with engine.begin() as connection:
                await PlanRepository(connection).append(phase.a, UUID(goal), published)
        finally:
            await engine.dispose()

    skipped = validate_plan(
        {**revised, "revision": 3}, PlanContext(UUID(goal), 3, f"fixture:{phase.a}")
    )
    with pytest.raises(PlanRejected, match="PLAN_REVISION_CONFLICT"):
        asyncio.run(store(skipped))

    changed_target = f"fixture:{phase.b}"
    wrong_context = PlanContext(UUID(goal), 2, changed_target)
    wrong_scope = {
        **revised,
        "scope_digest": wrong_context.scope_digest,
        "tasks": [
            {
                **task,
                "input_refs": [
                    changed_target if ref == f"fixture:{phase.a}" else ref
                    for ref in task["input_refs"]
                ],
            }
            for task in revised["tasks"]
        ],
    }
    wrong = validate_plan(wrong_scope, wrong_context)
    with pytest.raises(PlanRejected, match="PLAN_SCOPE_MISMATCH"):
        asyncio.run(store(wrong))

    asyncio.run(store(trusted))
    assert phase.query(
        "SELECT revision, plan_hash FROM plans.plan_revisions WHERE goal_id=%s ORDER BY revision",
        (goal,),
    ) == [(1, first["plan_hash"]), (2, trusted.plan_hash)]
    assert phase.query("SELECT count(*) FROM tasks.task_attempts") == [(0,)]
    assert_no_execution(phase)


@pytest.mark.gate("P03-T06")
def test_planner_rejects_out_of_scope_model_after_one_repair_without_task_attempts(client, phase):
    d = response_ok(draft(client, phase))
    goal = UUID(committed(commit(client, phase, d["id"], str(uuid4()), version=d["version"])))
    target = f"fixture:{phase.a}"
    context = PlanContext(goal, 1, target)
    proposal = json.loads((ROOT / "contracts/plan.example.json").read_text())
    proposal.update(goal_id=str(goal), scope_digest=context.scope_digest)
    proposal["tasks"][0]["input_refs"] = ["foreign-fixture"]

    class Model:
        def __init__(self):
            self.repairs = []

        async def complete(self, request):
            self.repairs.append(request.repair)
            return Completion(json.dumps(proposal), 4, 40)

    async def plan():
        model = Model()
        engine = create_async_engine(phase.gateway.url())
        try:
            gateway = ModelGateway(engine, providers={"fake-a": model})
            planner = Planner(engine, gateway=gateway)
            with pytest.raises(PlanRejected, match="PLAN_INPUT_SCOPE"):
                await planner.generate(
                    project_id=phase.a, goal_id=goal, revision=1, target_ref=target
                )
            assert model.repairs == [False, True]
        finally:
            await engine.dispose()

    asyncio.run(plan())
    assert phase.query("SELECT count(*) FROM plans.plan_revisions") == [(0,)]
    assert phase.query("SELECT count(*) FROM tasks.task_attempts") == [(0,)]
    assert_no_execution(phase)
