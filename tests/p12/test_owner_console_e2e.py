"""Actual Chromium + React against scoped fixture gateway, PG, Temporal and MinIO."""

import asyncio
import json
import os
import shutil
import socket
import time
from contextlib import AsyncExitStack, asynccontextmanager, closing, contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from conftest import (
    ROOT,
    connect,
    create_runtime_goal,
    create_workflow_goal,
    workflow_auth,
)
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

from agent_runtime import FixtureRunner
from buddy.artifact_service import ArtifactService
from buddy.gateway.app import create_app
from buddy.model_gateway.fixture import FixtureModel
from buddy.model_gateway.service import ModelGateway
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.relay import Relay
from buddy.workflows.runtime import RuntimeDispatch
from buddy.workflows.worker import build_worker
from executor.service import Executor
from executor.worker import build_worker as build_executor
from fixture_launcher import DockerSandbox
from fixture_launcher.worker import _LaunchOnly
from integrations.fake_provider import FakeProvider
from integrations.github.reconcile import GitReadback
from integrations.github.write_adapter import GitWriteAdapter
from integrations.ingress.signing import fixture_signature
from integrations.ingress.webhook import PROVIDER
from integrations.model_providers.fake_provider_a import FakeProviderA
from integrations.provider_types import FakeMode

_WEB = ROOT / "apps/web-console"
_FALLBACK_CHROME = (
    Path.home()
    / "Library/Caches/ms-playwright/chromium_headless_shell-1243"
    / "chrome-headless-shell-mac-arm64/chrome-headless-shell"
)
_XSS = '<img src=x onerror="window.__buddyUnsafe=true">'

pytestmark = [pytest.mark.e2e, pytest.mark.integration]


@pytest.fixture
def owner_console_db(github_database):
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    return github_database


class _LoopbackServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        yield


def _listener():
    handle = socket.socket()
    handle.bind(("127.0.0.1", 0))
    return handle


@asynccontextmanager
async def _stop_process(*args, **kw):
    process = await asyncio.create_subprocess_exec(*args, **kw)
    try:
        yield process
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                process.kill()
                await process.wait()


async def _wait_http(target, process=None):
    async with (
        asyncio.timeout(15),
        httpx2.AsyncClient(timeout=1, trust_env=False) as client,
    ):
        while process is None or process.returncode is None:
            try:
                if (await client.get(target)).status_code == 200:
                    return
            except httpx2.RequestError:
                pass
            await asyncio.sleep(0.05)
    pytest.fail("isolated console dependency did not start")


@asynccontextmanager
async def _serve_ui(db, blobs, output):
    node = shutil.which("node")
    vite = _WEB / "node_modules/vite/bin/vite.js"
    if not node or not vite.is_file() or not (_WEB / "node_modules/playwright-core").is_dir():
        pytest.fail("P12 browser dependencies required: npm ci in apps/web-console")
    with closing(_listener()) as api_socket, closing(_listener()) as reserve:
        api_port, web_port = api_socket.getsockname()[1], reserve.getsockname()[1]
        reserve.close()
        api_origin = f"http://127.0.0.1:{api_port}"
        ui_origin = f"http://127.0.0.1:{web_port}"
        settings = db.settings.model_copy(
            update={
                "allowed_origin": ui_origin,
                "request_limit_per_minute": 600,
                "actor_limit_per_minute": 600,
            }
        )
        server = _LoopbackServer(
            uvicorn.Config(
                create_app(
                    settings, db.gateway, artifact_store=blobs.read_only() if blobs else None
                ),
                host="127.0.0.1",
                port=api_port,
                access_log=False,
                log_level="error",
                timeout_graceful_shutdown=3,
                proxy_headers=False,
            )
        )
        api = asyncio.create_task(server.serve(sockets=[api_socket]))
        try:
            await _wait_http(api_origin + "/health/ready")
            env = {
                "PATH": os.environ["PATH"],
                "HOME": str(Path.home()),
                "BUDDY_WEB_API_ORIGIN": api_origin,
            }
            async with _stop_process(
                node,
                str(vite),
                "build",
                "--outDir",
                str(output),
                cwd=_WEB,
                env=env,
                stderr=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
            ) as build:
                _, failure = await build.communicate()
                if build.returncode:
                    pytest.fail(f"React/Vite production build failed: {failure.decode()[-2500:]}")
            async with _stop_process(
                node,
                str(vite),
                "preview",
                "--outDir",
                str(output),
                "--host",
                "127.0.0.1",
                "--port",
                str(web_port),
                "--strictPort",
                cwd=_WEB,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            ) as web:
                await _wait_http(ui_origin + "/", web)
                yield node, ui_origin
        finally:
            server.should_exit = True
            await api


async def _inbox_fixtures(db, origin):
    headers = workflow_auth(db)
    keys = ("Synthetic request from North Library", "Synthetic request for closure", _XSS)
    ids = []
    async with httpx2.AsyncClient(base_url=origin, timeout=5, trust_env=False) as client:
        for words in keys:
            body = json.dumps(
                {
                    "event_type": "webhook.message",
                    "source_account_id": "account-a",
                    "external_event_id": f"p12-{uuid4().hex}",
                    "content": words,
                }
            ).encode()
            ts = str(int(time.time()))
            signature = fixture_signature(
                db.settings.fixture_ingress_key.get_secret_value(), PROVIDER, "account-a", ts, body
            )
            posted = await client.post(
                f"/api/v1/webhooks/{PROVIDER}",
                headers={
                    "Content-Type": "application/json",
                    "X-Buddy-Source": "account-a",
                    "X-Buddy-Timestamp": ts,
                    "X-Buddy-Signature": signature,
                },
                content=body,
            )
            assert posted.status_code in (200, 202), posted.status_code
            inbox = posted.json()["inbox_id"]
            suggestion = await client.post(
                f"/api/v1/inbox/{inbox}/suggestions",
                params={"project_id": str(db.project_a)},
                headers=headers,
                json={"expected_version": 1},
            )
            assert suggestion.status_code == 201, suggestion.status_code
            ids.append(inbox)
    return ids


@asynccontextmanager
async def _workflows(db, address, blobs, *, sealed, ask_owner):
    client = await Client.connect(address, identity="p12-local-console-acceptance")
    queue = f"p12-console-{uuid4().hex}"
    core = create_async_engine(db.worker.url(), hide_parameters=True)
    bridge = create_async_engine(db.relay.url(), hide_parameters=True)
    private = create_async_engine(db.executor.url(), hide_parameters=True)
    enabled = asyncio.Event()
    enabled.set()
    relay = Relay(bridge, client, queue)
    runner = None
    ambiguous: set[UUID] = set()
    continue_reconciliation = asyncio.Event()

    class ControlledGit(GitWriteAdapter):
        async def execute(self, action, *args):
            if UUID(action.goal_id) in ambiguous:
                return await GitWriteAdapter(db.provider.url(), FakeMode.UNKNOWN).execute(
                    action, *args
                )
            return await super().execute(action, *args)

        async def reconcile(self, action, *args):
            if UUID(action.goal_id) in ambiguous:
                await continue_reconciliation.wait()
            return await super().reconcile(action, *args)

    try:
        if sealed:
            sandbox = await DockerSandbox.build()
            runner = RuntimeDispatch(
                FixtureRunner(_LaunchOnly(sandbox), FixtureModel(ModelGateway(core))), sandbox
            )
        acts = GoalActivities(
            core,
            fixture=FixtureBehavior(ask_owner=ask_owner),
            runtime=runner,
            artifacts=ArtifactService(core, blobs) if sealed else None,
            github=GitReadback(db.github_reader.url()) if sealed else None,
        )

        async def relay_loop():
            while True:
                await enabled.wait()
                result = await relay.deliver_one()
                if result not in (None, "DELIVERED"):
                    raise RuntimeError(f"disposable console relay {result}")
                await asyncio.sleep(0.08)

        async with AsyncExitStack() as resources:
            if sealed:
                await resources.enter_async_context(
                    build_executor(
                        client,
                        Executor(
                            private,
                            FakeProvider(db.provider.url()),
                            github=ControlledGit(db.provider.url()),
                        ),
                    )
                )
            worker = build_worker(client, acts, task_queue=queue)
            await worker.__aenter__()
            pump = asyncio.create_task(relay_loop())

            async def control(op, args):
                nonlocal worker
                if op == "pause-worker":
                    assert worker is not None
                    await worker.__aexit__(None, None, None)
                    worker = None
                elif op == "resume-worker":
                    assert worker is None
                    worker = build_worker(client, acts, task_queue=queue)
                    await worker.__aenter__()
                elif op == "hold-relay":
                    enabled.clear()
                elif op == "resume-relay":
                    enabled.set()
                elif op == "seed-runtime":
                    assert sealed
                    key = await asyncio.to_thread(create_runtime_goal, db)
                    if args.get("ambiguous"):
                        ambiguous.add(key)
                    return str(key)
                elif op == "release-reconciliation":
                    continue_reconciliation.set()
                elif op == "goal-count":
                    with connect(db.admin) as conn:
                        return conn.execute(
                            "SELECT count(*) FROM goals.goals WHERE project_id=%s", (db.project_a,)
                        ).fetchone()[0]
                elif op == "checks":
                    return await asyncio.to_thread(_checks, db, UUID(args["goal_id"]))
                elif op == "expire-action":
                    await asyncio.to_thread(_expire, db, UUID(args["action_id"]))
                else:
                    raise ValueError("unknown fixture control")
                return None

            try:
                yield control
                if pump.done():
                    pump.result()
            finally:
                continue_reconciliation.set()
                pump.cancel()
                with suppress(asyncio.CancelledError):
                    await pump
                if worker is not None:
                    await worker.__aexit__(None, None, None)
    finally:
        for engine in (private, bridge, core):
            await engine.dispose()


def _expire(db, action):
    # Disposable fixture clock fault scoped to an exact as-yet unapproved action.
    with connect(db.admin) as admin:
        count = admin.execute(
            """
            UPDATE policy.action_proposals SET expires_at=clock_timestamp()-interval '1 second'
            WHERE id=%s AND project_id=%s AND state='NEEDS_APPROVAL'
            """,
            (action, db.project_a),
        ).rowcount
        assert count == 1


def _checks(db, goal):
    with connect(db.admin) as admin:
        [status] = admin.execute(
            "SELECT status FROM goals.goals WHERE id=%s AND project_id=%s", (goal, db.project_a)
        ).fetchone()
        [questions] = admin.execute(
            """
            SELECT count(*) FROM owner_decisions.answers r
            JOIN owner_decisions.questions q ON q.id=r.question_id WHERE q.goal_id=%s
            """,
            (goal,),
        ).fetchone()
        actions = admin.execute(
            """
            SELECT p.operation,p.state,count(a.id) FROM policy.action_proposals p
            LEFT JOIN policy.approvals a ON a.action_id=p.id
            WHERE p.goal_id=%s GROUP BY p.operation,p.state ORDER BY p.operation
            """,
            (goal,),
        ).fetchall()
        effects = admin.execute(
            """
            SELECT r.operation FROM executor.github_receipts r
            WHERE r.goal_id=%s ORDER BY r.operation
            """,
            (goal,),
        ).fetchall()
        return {"status": status, "questions": questions, "actions": actions, "effects": effects}


async def _playwright(db, blobs, address, name, tmp_path, *, sealed, question):
    screenshot_dir = Path(os.getenv("BUDDY_P12_SCREENSHOT_DIR", str(tmp_path / "screenshots")))
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    browser_override = os.getenv("BUDDY_CHROMIUM_PATH") or (
        str(_FALLBACK_CHROME) if _FALLBACK_CHROME.is_file() else None
    )
    async with (
        asyncio.timeout(180),
        _serve_ui(db, blobs, tmp_path / "web-dist") as (node, base),
        _workflows(db, address, blobs, sealed=sealed, ask_owner=question) as control,
        _stop_process(
            node,
            str(_WEB / "e2e/owner-console.mjs"),
            cwd=_WEB,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        ) as browser,
    ):
        tokens = [
            workflow_auth(db, who)["Authorization"].removeprefix("Bearer ") for who in ("a", "b")
        ]
        inbox_ids = await _inbox_fixtures(db, base) if not sealed else []
        options = {
            "origin": base,
            "mode": name,
            "token": tokens[0],
            "other": tokens[1],
            "project": str(db.project_a),
            "otherProject": str(db.project_b),
            "inboxIds": inbox_ids,
            "target": browser_override,
            "screenshots": str(screenshot_dir),
            "xss": _XSS,
        }
        assert browser.stdin and browser.stdout and browser.stderr

        async def message(value):
            browser.stdin.write(json.dumps(value).encode() + b"\n")
            await browser.stdin.drain()

        await message(options)
        result = None
        async for row in browser.stdout:
            request = json.loads(row)
            if "result" in request:
                result = request["result"]
                continue
            assert set(request) == {"op", "args"}
            try:
                value = await control(request["op"], request["args"])
            except Exception as exc:
                await message({"error": type(exc).__name__})
                raise
            await message({"value": value})
        done = await browser.wait()
        if done:
            failure = (await browser.stderr.read()).decode(errors="replace")
            for token in tokens:
                failure = failure.replace(token, "<synthetic token redacted>")
            pytest.fail(f"isolated Chromium run failed:\n{failure[-4200:]}")
        assert isinstance(result, dict)
        return result


@pytest.mark.gate("P12-T01")
@pytest.mark.gate("P12-T02")
@pytest.mark.gate("P12-T07")
@pytest.mark.gate("P12-T08")
@pytest.mark.gate("P12-T09")
@pytest.mark.gate("P12-T12")
def test_web_inbox_draft_owner_question_and_mobile_accessibility(
    owner_console_db, encrypted_blobs, temporal_address, tmp_path, monkeypatch, record_property
):
    complete = FakeProviderA.complete

    async def echo_hostile_fixture_only(self, request):
        reply = await complete(self, request)
        if request.purpose != "inbox_summary" or _XSS not in (request.untrusted_text or ""):
            return reply
        # An intentionally hostile output from the local synthetic provider still
        # travels through the actual pipeline, schema and persisted scoped API.
        raw = json.dumps({**json.loads(reply.raw), "summary": _XSS})
        return replace(reply, raw=raw)

    monkeypatch.setattr(FakeProviderA, "complete", echo_hostile_fixture_only)
    result = asyncio.run(
        _playwright(
            owner_console_db,
            encrypted_blobs,
            temporal_address,
            "desk",
            tmp_path,
            sealed=False,
            question=True,
        )
    )
    for name, value in result.items():
        record_property(name, value)


@pytest.mark.gate("P12-T02")
@pytest.mark.gate("P12-T04")
@pytest.mark.gate("P12-T05")
def test_web_protected_exact_approval_reconnect_and_partial(
    owner_console_db, encrypted_blobs, temporal_address, tmp_path, record_property
):
    result = asyncio.run(
        _playwright(
            owner_console_db,
            encrypted_blobs,
            temporal_address,
            "protected",
            tmp_path,
            sealed=True,
            question=False,
        )
    )
    for name, value in result.items():
        record_property(name, value)


@pytest.mark.gate("P12-T01")
@pytest.mark.gate("P12-T07")
@pytest.mark.gate("P12-T12")
def test_web_direct_draft_conflict_session_and_open_notification(
    owner_console_db, tmp_path, record_property
):
    # This additional browser drill needs live scoped records, not a Temporal or MinIO process.
    from p12.test_notifications import _create_question

    db = owner_console_db
    goal, notice, question = _create_question(db)
    other_goal, notice_move, question_move = _create_question(db)
    owner_goal_ids = [goal, other_goal] + [create_workflow_goal(db) for _ in range(19)]
    foreign_goal = create_workflow_goal(db, owner="b")
    with connect(db.admin) as conn:
        # Real additional memberships, ordered after the main fixture project.
        conn.execute(
            """
            WITH supplemental AS (
                INSERT INTO identity.projects (id,scope_key,name)
                SELECT ('ffffffff-ffff-4fff-8fff-' || lpad(n::text, 12, '0'))::uuid,
                       'console-project-' || n, 'Console fixture ' || n
                FROM generate_series(1,20) AS n
                RETURNING id
            )
            INSERT INTO identity.memberships(actor_id,project_id,role)
            SELECT m.actor_id,s.id,'owner'
            FROM identity.memberships m CROSS JOIN supplemental s
            WHERE m.project_id=%s AND m.role='owner'
            """,
            (db.project_a,),
        )
    tokens = [workflow_auth(db, who)["Authorization"].removeprefix("Bearer ") for who in ("a", "b")]
    browser_override = os.getenv("BUDDY_CHROMIUM_PATH") or (
        str(_FALLBACK_CHROME) if _FALLBACK_CHROME.is_file() else None
    )

    # Lists are newest first, so the 21st goal is the oldest one.
    with connect(db.admin) as conn:
        (oldest_goal,) = conn.execute(
            "SELECT id FROM goals.goals WHERE project_id=%s ORDER BY created_at,id LIMIT 1",
            (db.project_a,),
        ).fetchone()

    async def drill():
        async with (
            asyncio.timeout(50),
            _serve_ui(db, None, tmp_path / "web-dist") as (node, base),
            _stop_process(
                node,
                str(Path(__file__).with_name("direct-console.mjs")),
                cwd=_WEB,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            ) as browser,
        ):
            result, err = await browser.communicate(
                json.dumps(
                    {
                        "origin": base,
                        "token": tokens[0],
                        "other": tokens[1],
                        "project": str(db.project_a),
                        "notice": str(notice),
                        "goalPageTwo": str(oldest_goal),
                        "foreignGoal": str(foreign_goal),
                        "question": str(question),
                        "noticeMove": str(notice_move),
                        "questionMove": str(question_move),
                        "target": browser_override,
                    }
                ).encode()
            )
            if browser.returncode:
                failure = err.decode(errors="replace")
                for bearer in tokens:
                    failure = failure.replace(bearer, "<synthetic token redacted>")
                pytest.fail(f"isolated direct-draft Chromium drill failed:\n{failure[-3500:]}")
            return json.loads(result)

    for name, value in asyncio.run(drill()).items():
        record_property(name, value)
    with connect(db.admin) as conn:
        assert conn.execute("SELECT count(*) FROM goals.goals").fetchone() == (
            len(owner_goal_ids) + 1,
        )
        assert conn.execute(
            "SELECT state FROM owner_decisions.questions WHERE goal_id IN (%s,%s)",
            (goal, other_goal),
        ).fetchall() == [("OPEN",), ("OPEN",)]
        assert conn.execute("SELECT count(*) FROM policy.approvals").fetchone() == (0,)
