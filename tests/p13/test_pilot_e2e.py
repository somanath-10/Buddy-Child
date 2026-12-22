"""Continuous P13 local synthetic workflow, independent evidence and L0 readback."""

import asyncio
import json
import secrets
import time
from contextlib import asynccontextmanager, closing, suppress
from hashlib import sha256
from uuid import UUID, uuid4

import httpx2
import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, workflow_auth
from p05_support import command as approval_for
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p09_support import feed_process, rows
from p11.test_registry import release_database as release_database
from p12.test_owner_console_e2e import _listener, _LoopbackServer
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client
from temporalio.worker import Replayer

from agent_runtime import FixtureRunner
from buddy.artifact_service import ArtifactService
from buddy.gateway.app import create_app
from buddy.model_gateway.fixture import FixtureModel
from buddy.model_gateway.service import ModelGateway
from buddy.shadow_observer.client import AdviceClient
from buddy.shadow_observer.producer import ShadowProducer
from buddy.shadow_observer.service import ShadowObserver
from buddy.shadow_observer.store import ObservationStore
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.goal_workflow import GoalWorkflow
from buddy.workflows.relay import Relay, workflow_id
from buddy.workflows.runtime import RuntimeDispatch
from buddy.workflows.worker import build_worker
from child_ai.advice_api import _lookup
from child_ai.advice_api import create_app as create_advice
from child_ai.ingestion.pull_worker import PullWorker
from child_ai.migrate import upgrade
from child_ai.store import Store
from common.runtime_fixture import PATCH_BYTES, PATCH_DIGEST
from executor.service import Executor
from executor.worker import build_worker as build_executor
from fixture_launcher import DockerSandbox
from fixture_launcher.worker import _LaunchOnly
from integrations.fake_provider import FakeProvider
from integrations.github.reconcile import GitReadback
from integrations.github.write_adapter import GitWriteAdapter
from integrations.ingress.signing import fixture_signature
from integrations.ingress.webhook import PROVIDER


@pytest.fixture
def pilot_database(learning_database):
    db = learning_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    roles = {}
    with connect(db.admin) as admin:
        for role in ("buddy_shadow_submitter", "buddy_shadow_observer"):
            password = secrets.token_hex(32)
            admin.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
            roles[role] = db.admin.model_copy(
                update={"user": role, "password": SecretStr(password)}
            )
    return db, roles


@asynccontextmanager
async def _http(app):
    with closing(_listener()) as sock:
        port = sock.getsockname()[1]
        server = _LoopbackServer(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                access_log=False,
                proxy_headers=False,
                log_level="error",
                timeout_graceful_shutdown=3,
            )
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    if task.done():
                        task.result()
                        pytest.fail("owned process did not start")
                    await asyncio.sleep(0.02)
            yield port
        finally:
            server.should_exit = True
            await task


async def _poll(fetch, accept):
    async with asyncio.timeout(35):
        while True:
            value = await fetch()
            if accept(value):
                return value
            await asyncio.sleep(0.12)


class Owner:
    def __init__(self, db, api):
        self.db, self.api = db, api

    async def request(self, method, path, *, status=200, who="a", data=None, key=None):
        headers = workflow_auth(self.db, who)
        if key is not None:
            headers["Idempotency-Key"] = key
        response = await self.api.request(
            method,
            path,
            params={"project_id": str(self.db.project_a)},
            headers=headers,
            json=data,
        )
        assert response.status_code == status, (method, path, response.status_code)
        return response.json()

    async def start_from_signed_inbox(self):
        body = json.dumps(
            {
                "event_type": "webhook.message",
                "source_account_id": "account-a",
                "external_event_id": f"pilot-{uuid4().hex}",
                "content": "Synthetic owner requests a local fixture repository review.",
            }
        ).encode()
        ts = str(int(time.time()))
        signature = fixture_signature(
            self.db.settings.fixture_ingress_key.get_secret_value(), PROVIDER, "account-a", ts, body
        )
        response = await self.api.post(
            f"/api/v1/webhooks/{PROVIDER}",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Buddy-Source": "account-a",
                "X-Buddy-Timestamp": ts,
                "X-Buddy-Signature": signature,
            },
        )
        assert response.status_code == 202
        inbox = response.json()["inbox_id"]
        proposal = await self.request(
            "POST",
            f"/api/v1/inbox/{inbox}/suggestions",
            status=201,
            data={"expected_version": 1},
        )
        accepted = await self.request(
            "POST",
            f"/api/v1/suggestions/{proposal['id']}/decision",
            key=str(uuid4()),
            data={"expected_version": proposal["version"], "decision": "accept"},
        )
        assert rows(self.db, "SELECT count(*) FROM goals.goals") == [(0,)]
        draft = await self.request("GET", f"/api/v1/intent-drafts/{accepted['draft_id']}")
        edited = await self.request(
            "PATCH",
            f"/api/v1/intent-drafts/{draft['id']}",
            data={
                "expected_version": draft["version"],
                "intent": "review_repository",
                "target": "demo",
                "criteria": ["tests_pass"],
                "constraints": {"deploy": False},
            },
        )
        committed = await self.request(
            "POST",
            "/api/v1/goals",
            status=202,
            key=str(uuid4()),
            data={
                "project_id": str(self.db.project_a),
                "draft_id": draft["id"],
                "expected_version": edited["version"],
            },
        )
        return committed["goal_id"]

    async def approved_action(self, goal, operation):
        async def matching():
            response = await self.request("GET", f"/api/v1/goals/{goal}/actions")
            for item in response["items"]:
                ref = item["action_id"]
                action = await self.request("GET", f"/api/v1/actions/{ref}")
                if action["action"]["payload"]["operation"] == operation:
                    return action
            return None

        action = await _poll(matching, lambda value: value is not None)
        assert action["state"] == "NEEDS_APPROVAL"
        data, key = approval_for(action), str(uuid4())
        resource = f"/api/v1/actions/{data['action_id']}/approval"
        await self.request("POST", resource, data=data, key=key, status=404, who="b")
        accepted = await self.request("POST", resource, data=data, key=key, status=202)
        assert (await self.request("POST", resource, data=data, key=key, status=202)) == accepted
        return action


@asynccontextmanager
async def _operational(db, roles, address, blobs, learner):
    sandbox = await DockerSandbox.build()
    client = await Client.connect(address, identity="p13-pilot-owned-synthetic")
    queue = f"p13-local-{uuid4().hex}"
    role_settings = [db.worker, db.relay, db.executor, *roles.values()]
    core, bridge, private, submit, observe = [
        create_async_engine(settings.url(), hide_parameters=True) for settings in role_settings
    ]
    secret, signing_key = secrets.token_hex(32), secrets.token_hex(32)
    advice_password = secrets.token_hex(32)
    with connect(learner.admin, autocommit=True) as admin:
        upgrade(admin, learner.learner.password.get_secret_value(), advice_password=advice_password)
    read_only_advice = _lookup(
        {
            "host": learner.admin.host,
            "port": learner.admin.port,
            "dbname": learner.admin.name,
            "connect_timeout": 2,
        },
        advice_password,
    )
    try:
        async with _http(
            create_advice(token=secret, signing_key=signing_key, lookup=read_only_advice)
        ) as advice_port:
            producer = ShadowProducer(submit)
            observer = ShadowObserver(
                ObservationStore(observe),
                AdviceClient("127.0.0.1", advice_port, secret, signing_key),
            )
            launcher = FixtureRunner(_LaunchOnly(sandbox), FixtureModel(ModelGateway(core)))
            acts = GoalActivities(
                core,
                fixture=FixtureBehavior(ask_owner=True),
                runtime=RuntimeDispatch(launcher, sandbox),
                artifacts=ArtifactService(core, blobs),
                github=GitReadback(db.github_reader.url()),
                shadow=producer,
            )
            relay = Relay(bridge, client, queue)
            executor = Executor(
                private, FakeProvider(db.provider.url()), github=GitWriteAdapter(db.provider.url())
            )

            async def pump():
                while True:
                    assert await relay.deliver_one() in ("DELIVERED", None)
                    await asyncio.sleep(0.12)

            async with (
                build_worker(client, acts, task_queue=queue),
                build_executor(client, executor),
            ):
                relay_task = asyncio.create_task(pump())
                try:
                    yield client, producer, observer
                    if relay_task.done():
                        relay_task.result()
                finally:
                    relay_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await relay_task
    finally:
        for engine in (observe, submit, private, bridge, core):
            await engine.dispose()


def _real_pull(learner, db):
    with feed_process(db) as feed, connect(learner.learner, autocommit=True) as conn:
        store = Store(conn)
        assert store.cursor(db.stream) == 0
        poller = PullWorker(store, feed)
        assert poller.poll() == 2
        assert poller.poll() == 0
        assert store.cursor(db.stream) == 2
        dataset = store.effective(db.stream)
        assert len(dataset) == 2 and [item["label"] for item in dataset] == ["success", "success"]
        return store.checksum(db.stream)


@pytest.mark.gate("P13-T07")
@pytest.mark.gate("P13-T08")
@pytest.mark.integration
@pytest.mark.e2e
def test_pilot_whole_scope_committed_to_verified_experience_in_app(
    pilot_database, release_database, temporal_address, encrypted_blobs, record_property
):
    db, roles = pilot_database

    async def scenario():
        # This one high-frequency acceptance harness deliberately polls several
        # independent projections at once, still with bounded fixture-only caps.
        settings = db.settings.model_copy(
            update={"request_limit_per_minute": 320, "actor_limit_per_minute": 240}
        )
        async with (
            asyncio.timeout(120),
            _operational(db, roles, temporal_address, encrypted_blobs, release_database) as (
                temporal,
                producer,
                observer,
            ),
            _http(
                create_app(
                    settings,
                    db.gateway,
                    allow_isolated_goals=True,
                    artifact_store=encrypted_blobs.read_only(),
                )
            ) as port,
            httpx2.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=5
            ) as api,
        ):
            owner = Owner(db, api)
            goal = await owner.start_from_signed_inbox()
            base = f"/api/v1/goals/{goal}"
            question_page = await _poll(
                lambda: owner.request("GET", base + "/questions"),
                lambda response: any(item["state"] == "OPEN" for item in response["items"]),
            )
            [question] = question_page["items"]
            # A real private signed cold learner answers before the operational
            # goal completes. Its abstentions cannot appear to the owner yet.
            for _ in range(2):
                assert await producer.once()
                assert await observer.poll_one() == "ABSTAIN"
            scoped = base + "/learning-summary"
            assert (await owner.request("GET", scoped))["observations"] == []
            assert (await owner.request("GET", scoped, status=404, who="b"))["code"] == "NOT_FOUND"

            answer = f"/api/v1/questions/{question['question_id']}/answer"
            payload = {
                "decision_digest": question["decision_digest"],
                "expected_version": question["version"],
                "response_kind": "choice",
                "choice_id": "continue",
            }
            await owner.request("POST", answer, data=payload, key=str(uuid4()), status=202)
            assert rows(db, "SELECT count(*) FROM policy.approvals") == [(0,)]
            branch = await owner.approved_action(goal, "github.publish_branch")
            pull = await owner.approved_action(goal, "github.create_pull_request")
            assert branch["action_hash"] != pull["action_hash"]
            handle = temporal.get_workflow_handle(workflow_id(UUID(goal)))
            assert await handle.result(follow_runs=False) == "COMPLETED"
            history = await handle.fetch_history()
            replay = await Replayer(workflows=[GoalWorkflow]).replay_workflow(history)
            assert replay.replay_failure is None
            assert b"beta_v1_unavailable" not in b"".join(
                e.SerializeToString() for e in history.events
            )
            assert rows(db, "SELECT count(*) FROM executor.action_attempts") == [(2,)]
            assert rows(db, "SELECT count(*) FROM policy.approvals") == [(2,)]
            assert rows(db, "SELECT count(*) FROM fake_provider.github_effects") == [(2,)]

            verification = await owner.request("GET", base + "/verification")
            assert verification["status"] == "COMPLETED"
            assert [receipt["action_hash"] for receipt in verification["receipts"]] == [
                branch["action_hash"],
                pull["action_hash"],
            ]
            artifact = verification["receipts"][0]["artifact_id"]
            assert artifact in await owner.request("GET", base + "/artifacts")
            artifact_resource = f"/api/v1/artifacts/{artifact}"
            metadata = await owner.request("GET", artifact_resource)
            assert metadata["sha256"] == PATCH_DIGEST
            download = await api.get(
                artifact_resource + "/download",
                params={"project_id": str(db.project_a)},
                headers=workflow_auth(db),
            )
            assert download.status_code == 200 and download.content == PATCH_BYTES
            assert sha256(download.content).hexdigest() == metadata["sha256"]
            await owner.request("GET", artifact_resource, status=404, who="b")

            linked = (await owner.request("GET", scoped))["observations"]
            assert len(linked) == len(verification["outcomes"]) == 2
            assert {observation["actual_outcome_id"] for observation in linked} == {
                actual["outcome_id"] for actual in verification["outcomes"]
            }
            assert all(
                row["status"] == "ABSTAIN"
                and row["actual_label"] == "success"
                and not row["prospective_eligible"]
                and row["advice"]["mode"] == "L0"
                and row["advice"]["reason"] == "unavailable"
                and not row["advice"]["ranked"]
                for row in linked
            )
            assert len((await owner.request("GET", "/api/v1/audit"))["items"]) > 0
            assert (await owner.request("GET", base + "/workflow"))["status"] == "COMPLETED"
            notices = await owner.request("GET", "/api/v1/notifications")
            question_notice = next(
                n for n in notices["items"] if n["subject_kind"] == "owner_question"
            )
            state = f"/api/v1/notifications/{question_notice['notification_id']}"
            await owner.request("POST", state + "/read", status=404, who="b")
            read = await owner.request("POST", state + "/read")
            assert read["read_at"]
            assert (await owner.request("POST", state + "/read"))["read_at"] == read["read_at"]
            await owner.request("POST", state + "/reply", data={"decision": "approve"}, status=404)
            assert rows(db, "SELECT count(*) FROM policy.approvals") == [(2,)]

            checksum = await asyncio.to_thread(_real_pull, release_database, db)
            assert rows(db, "SELECT through_seq FROM learning.feed_delivery_offsets") == [(2,)]
            return checksum, len(history.events)

    digest, event_count = asyncio.run(scenario())
    record_property("verified_git_effects_and_distinct_approvals", 2)
    record_property("tls_verified_artifact_sha256", PATCH_DIGEST)
    record_property("actual_async_l0_cold_abstentions_linked_only_after_verification", 2)
    record_property("verified_new_learner_cursor", 2)
    record_property("replayed_temporal_history_events", event_count)
    record_property("learner_effective_state_sha256", digest)
