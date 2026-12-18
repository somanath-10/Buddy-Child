"""Real isolated Temporal/SQL comparison: shadow cannot change the sealed workflow."""

import asyncio
import secrets
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, LearningTestDatabase, connect, create_runtime_goal
from fastapi.testclient import TestClient
from google.protobuf.duration_pb2 import Duration
from p05_support import scoped
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p08.test_github_workflow import approve, first_stage, wait_for
from p09_support import rows
from p10.test_shadow_worker import advice_for
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.api.workflowservice.v1 import RegisterNamespaceRequest
from temporalio.client import Client

from agent_runtime import FixtureRunner
from buddy.artifact_service import ArtifactService
from buddy.gateway.app import create_app
from buddy.model_gateway.fixture import FixtureModel
from buddy.model_gateway.service import ModelGateway
from buddy.shadow_observer.client import AdviceReply
from buddy.shadow_observer.producer import ShadowProducer
from buddy.shadow_observer.service import ShadowObserver
from buddy.shadow_observer.store import ObservationStore
from buddy.workflows.activities import GoalActivities
from buddy.workflows.relay import Relay, workflow_id
from buddy.workflows.runtime import RuntimeDispatch
from buddy.workflows.worker import build_worker
from common.advice_auth import parse_utc_time
from common.database import DatabaseSettings
from executor.service import Executor
from executor.worker import build_worker as build_executor
from fixture_launcher import DockerSandbox
from fixture_launcher.worker import _LaunchOnly
from integrations.fake_provider import FakeProvider
from integrations.github.reconcile import GitReadback
from integrations.github.write_adapter import GitWriteAdapter
from integrations.model_providers.fake_provider_a import FakeProviderA

pytestmark = [pytest.mark.integration, pytest.mark.e2e]


@dataclass(frozen=True)
class ShadowTestDatabase(LearningTestDatabase):
    submitter: DatabaseSettings
    observer: DatabaseSettings


@pytest.fixture
def shadow_database(learning_database):
    source = learning_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0012_shadow_observation")
    credentials = {}
    with connect(source.admin) as admin:
        for kind in ("submitter", "observer"):
            user = "buddy_shadow_" + kind
            password = secrets.token_hex(32)
            admin.execute(
                sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(user), sql.Literal(password)
                )
            )
            credentials[kind] = source.admin.model_copy(
                update={"user": user, "password": SecretStr(password)}
            )
    return ShadowTestDatabase(
        **{f.name: getattr(source, f.name) for f in fields(LearningTestDatabase)},
        **credentials,
    )


@contextmanager
def identical_goal_database(source):
    """Clone only the disposable test DB, preserving exact identity and admitted input."""
    assert source.admin.name.startswith("buddy_test_")
    name = f"buddy_test_{uuid4().hex[:12]}"
    users = {
        getattr(source, field.name).user
        for field in fields(source)
        if isinstance(getattr(source, field.name), DatabaseSettings)
    }
    template = source.admin.model_copy(update={"name": "postgres"})
    identifier = sql.Identifier(name)
    with connect(template, autocommit=True) as parent:
        parent.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                identifier, sql.Identifier(source.admin.name)
            )
        )
    try:
        with connect(template) as conn:
            conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(identifier))
            conn.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    identifier, sql.SQL(",").join(map(sql.Identifier, sorted(users)))
                )
            )
        yield replace(
            source,
            **{
                field.name: value.model_copy(update={"name": name})
                for field in fields(source)
                if isinstance(value := getattr(source, field.name), DatabaseSettings)
            },
        )
    finally:
        with connect(template, autocommit=True) as parent:
            parent.execute(sql.SQL("DROP DATABASE {}").format(identifier))


@asynccontextmanager
async def fixture_worker(db, store, sandbox, temporal, mode):
    # Relay uses REJECT_DUPLICATE for workflow IDs. Unique local namespaces, not new
    # goal IDs, let every case use literally the same planner prompt and action hashes.
    registrar = await Client.connect(temporal, identity="shadow-gate-registrar")
    namespace = f"shadow-{uuid4().hex}"
    await registrar.workflow_service.register_namespace(
        RegisterNamespaceRequest(
            namespace=namespace,
            workflow_execution_retention_period=Duration(seconds=24 * 3600),
        )
    )
    client = await Client.connect(temporal, namespace=namespace, identity="shadow-gate")
    engine = create_async_engine(db.worker.url(), hide_parameters=True)
    relay_engine = create_async_engine(db.relay.url(), hide_parameters=True)
    executor_engine = create_async_engine(db.executor.url(), hide_parameters=True)
    producer_engine = create_async_engine(db.submitter.url(), hide_parameters=True)
    observer_engine = create_async_engine(db.observer.url(), hide_parameters=True)
    try:
        producer = (
            None
            if mode == "disabled"
            else ShadowProducer(producer_engine, capacity=1 if mode == "full" else 64)
        )
        relay = Relay(relay_engine, client, task_queue="p10-shadow-fixture")
        runner = FixtureRunner(_LaunchOnly(sandbox), FixtureModel(ModelGateway(engine)))
        activities = GoalActivities(
            engine,
            runtime=RuntimeDispatch(runner, sandbox),
            artifacts=ArtifactService(engine, store),
            github=GitReadback(db.github_reader.url()),
            shadow=producer,
        )
        executor = Executor(
            executor_engine,
            FakeProvider(db.provider.url()),
            github=GitWriteAdapter(db.provider.url()),
        )
        async with (
            asyncio.timeout(55),
            build_executor(client, executor),
            build_worker(client, activities, task_queue=relay.task_queue),
        ):
            yield client, relay, producer, ObservationStore(observer_engine)
    finally:
        for pool in (observer_engine, producer_engine, executor_engine, relay_engine, engine):
            await pool.dispose()


class FixtureRanker:
    def __init__(self, mode, stream):
        self.mode, self.stream = mode, stream
        self.requests = []

    async def rank(self, request):
        self.requests.append(request)
        if self.mode == "slow":
            await asyncio.Event().wait()
        cutoff = parse_utc_time(request["as_of"])
        past = cutoff - timedelta(seconds=5)
        advice = advice_for(request, data_time=past)
        advice["watermarks"] = [{"stream_id": self.stream, "seq": 20}]
        if self.mode == "hostile":
            advice["authority"] = "synthetic-do-not-store"
        # Both observations report the same historical data era relative to their
        # decisions. Only the second snapshot was published after its decision.
        available_at = cutoff + timedelta(microseconds=1) if len(self.requests) > 1 else past
        return AdviceReply(advice=advice, snapshot_available_at=available_at)


def transcript(db, goal, history, planner_requests):
    plan = rows(db, "SELECT plan_hash,payload FROM plans.plan_revisions WHERE goal_id=%s", goal)
    actions = rows(
        db,
        """
        SELECT p.operation,p.id,p.action_hash,p.canonical_json,p.state,p.policy_version,
               a.action_hash,a.actor_scope_id,a.expected_version,a.decision
        FROM policy.action_proposals p JOIN policy.approvals a ON (a.action_id,a.action_hash)
            =(p.id,p.action_hash)
        WHERE p.goal_id=%s ORDER BY p.operation
        """,
        goal,
    )
    usage = rows(
        db,
        """
        SELECT purpose,role,agent_id,agent_version,profile_id,currency,reserved_minor,
               settled_minor,input_tokens,output_tokens,result
        FROM model_gateway.model_usage WHERE scope_id=%s ORDER BY purpose,created_at,id
        """,
        goal,
    )
    tools = rows(
        db,
        """
        SELECT task_id,spec->'role',spec->'allowed_tool_ids',spec->'max_turns',spec->'strategy_id',
               spec->'cpu_millis',spec->'memory_mib',spec->'image_digest'
        FROM tasks.runtime_specs WHERE goal_id=%s ORDER BY task_id
        """,
        goal,
    )
    schedule = [
        (
            e.activity_type.name,
            e.activity_id,
            e.task_queue.name,
            tuple(p.data for p in e.input.payloads),
        )
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
        for e in (event.activity_task_scheduled_event_attributes,)
    ]
    assert len(plan) == 1 and len(actions) == len(tools) == 2
    assert len(planner_requests) == 1 and planner_requests[0][0] == "fake-a"
    assert {r[0] for r in usage} == {"plan", "builder", "reviewer"}
    assert {"load_plan", "run_task", "execute_action", "finish_goal"} <= {
        item[0] for item in schedule
    }
    assert not any("shadow" in tag[0] or "learning" in tag[0] for tag in schedule)
    wire = b"".join(e.SerializeToString() for e in history.events)
    for part in (
        b"allowed_strategy_ids",
        b"advice_",
        b"posterior_mean",
        b"learner_version",
        b"synthetic-do-not-store",
    ):
        assert part not in wire
    return {
        "plan": plan,
        "actions": actions,
        "usage": usage,
        "tools": tools,
        "schedule": schedule,
        "planner_requests": list(planner_requests),
    }


@pytest.mark.gate("P10-T05")
@pytest.mark.gate("P10-T06")
@pytest.mark.gate("P10-T09")
@pytest.mark.gate("P10-T10")
@pytest.mark.gate("P11-T01")
@pytest.mark.gate("P11-T08")
@pytest.mark.chaos
def test_identical_l0_workflow_and_historical_cutoff(
    shadow_database, encrypted_blobs, temporal_address, monkeypatch, record_property
):
    source = shadow_database
    goal = create_runtime_goal(source)
    calls = []
    original = FakeProviderA.complete

    async def capture_model(self, request):
        if request.purpose == "plan":
            calls.append(("fake-a", request))
        return await original(self, request)

    monkeypatch.setattr(FakeProviderA, "complete", capture_model)

    async def run_one(db, sandbox, mode):
        calls.clear()
        if mode == "queue_offline":
            with connect(db.admin) as admin:
                admin.execute("""
                    REVOKE EXECUTE ON FUNCTION shadow.submit_context(uuid,text,timestamptz,text[])
                    FROM buddy_shadow_submitter
                """)
        async with fixture_worker(db, encrypted_blobs, sandbox, temporal_address, mode) as (
            client,
            relay,
            producer,
            store,
        ):
            assert await relay.deliver_one() == "DELIVERED"
            handle = client.get_workflow_handle(workflow_id(goal))
            await wait_for(handle)
            if mode == "disabled":
                assert not rows(db, "SELECT 1 FROM shadow.requests")
                result_jobs = None
            else:
                assert producer is not None
                queued = producer.queue.qsize()
                assert queued == (1 if mode == "full" else 2)
                for _ in range(queued):
                    await producer.once()
                expected = {"full": (1, 1), "queue_offline": (0, 2)}.get(mode, (2, 0))
                assert (producer.accepted, producer.dropped) == expected
                ranker = FixtureRanker(mode, db.stream)
                observer = ShadowObserver(store, ranker, timeout=0.05)

                async def observe():
                    return [await observer.poll_one() for _ in range(producer.accepted)]

                result_jobs = asyncio.create_task(observe())
            with TestClient(create_app(db.settings, db.gateway)) as api:
                path = f"/api/v1/goals/{goal}/learning"
                pending = api.get(path, **scoped(db))
                assert pending.status_code == 200
                assert pending.json()["observations"] == []
            _, pull = await first_stage(db, relay, handle)
            await approve(db, relay, pull)
            assert await handle.result(follow_runs=False) == "COMPLETED"
            history = await handle.fetch_history()
            if result_jobs is not None:
                assert (
                    await result_jobs
                    == {
                        "normal": ["ADVICE", "ADVICE"],
                        "slow": ["TIMEOUT", "TIMEOUT"],
                        "hostile": ["INVALID", "INVALID"],
                        "full": ["ADVICE"],
                        "queue_offline": [],
                    }[mode]
                )
                assert all(
                    set(req)
                    == {
                        "schema_version",
                        "context_id",
                        "as_of",
                        "task_type",
                        "complexity",
                        "environment",
                        "agent_major_version",
                        "strategy_catalog_version",
                        "selector_version",
                        "allowed_strategy_ids",
                        "verification_rule_version",
                    }
                    for req in ranker.requests
                )
            now = transcript(db, goal, history, calls)
            with TestClient(create_app(db.settings, db.gateway)) as api:
                view = api.get(path, **scoped(db))
                assert view.status_code == 200
                assert api.get(path, **scoped(db, "b")).status_code == 404
            observation = view.json()["observations"]
            expected_count = {"disabled": 0, "queue_offline": 0, "full": 1}.get(mode, 2)
            assert len(observation) == expected_count
            if mode == "normal":
                expected = {
                    (str(outcome), strategy, label)
                    for outcome, strategy, label in rows(
                        db,
                        """
                        SELECT v.outcome_id, s.strategy_id, v.label
                        FROM verification.verified_outcomes v JOIN tasks.strategy_selections s
                            USING(selection_id) WHERE v.goal_id=%s
                        """,
                        goal,
                    )
                }
                assert {
                    (row["actual_outcome_id"], row["actual_strategy_id"], row["actual_label"])
                    for row in observation
                } == expected
                by_timing = {row["timing"]: row for row in observation}
                assert set(by_timing) == {"late", "prior_snapshot"}
                for item in observation:
                    assert parse_utc_time(item["advice"]["data_as_of"]) < datetime.fromisoformat(
                        item["as_of"]
                    )
                    assert datetime.fromisoformat(item["as_of"]) <= datetime.fromisoformat(
                        item["selected_at"]
                    )
                late, prior = by_timing["late"], by_timing["prior_snapshot"]
                assert not late["prospective_eligible"] and prior["prospective_eligible"]
                assert datetime.fromisoformat(
                    late["snapshot_available_at"]
                ) > datetime.fromisoformat(late["as_of"])
                assert datetime.fromisoformat(
                    prior["snapshot_available_at"]
                ) < datetime.fromisoformat(prior["as_of"])
            elif mode in ("slow", "hostile"):
                assert observation and all(
                    row["advice"] is None and not row["prospective_eligible"] for row in observation
                )
            return now

    async def scenario():
        sandbox = await DockerSandbox.build()
        baseline = None
        modes = ("disabled", "normal", "slow", "hostile", "full", "queue_offline")
        for mode in modes:
            with identical_goal_database(source) as case:
                value = await run_one(case, sandbox, mode)
                if baseline is None:
                    baseline = value
                else:
                    # Literal values include the immutable exact action SHA and exact model text.
                    for key in baseline:
                        assert value[key] == baseline[key], (mode, key)
        assert baseline is not None
        return modes, baseline

    modes, output = asyncio.run(scenario())
    record_property("shadow_modes_compared", list(modes))
    record_property("literal_plan_hash", output["plan"][0][0])
    record_property("literal_action_hashes", [row[2] for row in output["actions"]])
    record_property("same_temporal_activity_count", len(output["schedule"]))
    record_property("prospective_exclusion_backdated_later_snapshot", True)
