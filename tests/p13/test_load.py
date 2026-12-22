"""Measured loopback-only P13 pressure. No credentials or external targets in evidence."""

import asyncio
import os
import platform
import resource
import socket
from collections import Counter
from contextlib import asynccontextmanager
from math import ceil
from time import monotonic, process_time
from uuid import UUID, uuid4

import psycopg
import pytest
import uvicorn
from conftest import connect, create_workflow_goal, workflow_auth
from httpx2 import AsyncClient, Limits
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client, WorkflowExecutionStatus

from buddy.gateway.app import create_app
from buddy.goals.repository import PROJECT_OUTSTANDING_CAP
from buddy.model_gateway.budgets import BudgetDenied, CapacityBusy, UsageLedger
from buddy.model_gateway.routing import A, Caller
from buddy.shadow_observer.producer import ShadowProducer
from buddy.workflows.activities import GoalActivities
from buddy.workflows.relay import Relay, workflow_id
from buddy.workflows.worker import build_worker
from common.runtime_fixture import fixture_spec
from fixture_launcher import docker as launcher

pytestmark = [pytest.mark.gate("P13-T04"), pytest.mark.load, pytest.mark.integration]


def latency(samples):
    ordered = sorted(samples)
    assert ordered
    return {
        f"p{pct}_ms": round(ordered[ceil(pct * len(ordered) / 100) - 1], 2) for pct in (50, 95, 99)
    }


def usage(start):
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "harness_cpu_seconds": round(process_time() - start, 3),
        "harness_pid_high_water_rss_MiB": round(
            rss / (2**20 if platform.system() == "Darwin" else 2**10), 2
        ),
    }


def sql(db, query, *args):
    with connect(db.admin) as conn:
        return conn.execute(query, args).fetchall()


@asynccontextmanager
async def loopback(db, *, actor_limit=2000):
    """Actual Uvicorn/TCP and authenticated gateway, no HTTP mocks."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        settings = db.settings.model_copy(
            update={
                "allowed_origin": base,
                "request_limit_per_minute": 4000,
                "actor_limit_per_minute": actor_limit,
            }
        )
        app = create_app(settings, db.gateway, fixture_surface="p04")
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                log_config=None,
                access_log=False,
                proxy_headers=False,
                timeout_graceful_shutdown=3,
            )
        )
        job = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    assert not job.done()
                    await asyncio.sleep(0.01)
            async with AsyncClient(
                base_url=base,
                trust_env=False,
                follow_redirects=False,
                timeout=8,
                limits=Limits(max_connections=52, max_keepalive_connections=16),
            ) as api:
                yield api
        finally:
            server.should_exit = True
            await asyncio.wait_for(job, timeout=5)


@asynccontextmanager
async def monitor(db):
    db_ps = db.admin
    password = db_ps.password
    assert password is not None
    peaks = {"db_connections_peak_sampled": 0, "db_active_peak_sampled": 0}
    async with await psycopg.AsyncConnection.connect(
        host=db_ps.host,
        port=db_ps.port,
        dbname=db_ps.name,
        user=db_ps.user,
        password=password.get_secret_value(),
        autocommit=True,
        connect_timeout=3,
    ) as conn:

        async def sample():
            while True:
                query = await conn.execute("""
                    SELECT count(*) AS total, count(*) FILTER (WHERE state='active') AS busy
                    FROM pg_stat_activity WHERE datname=current_database()
                    AND backend_type='client backend' AND pid<>pg_backend_pid()
                """)
                row = await query.fetchone()
                assert row is not None
                peaks["db_connections_peak_sampled"] = max(
                    peaks["db_connections_peak_sampled"], row[0]
                )
                peaks["db_active_peak_sampled"] = max(peaks["db_active_peak_sampled"], row[1])
                await asyncio.sleep(0.025)

        task = asyncio.create_task(sample())
        await asyncio.sleep(0)
        try:
            yield peaks
        finally:
            task.cancel()
            results = await asyncio.gather(task, return_exceptions=True)
            assert isinstance(results[0], asyncio.CancelledError)


async def wave(count, call):
    """Barrier starts the requested number of tasks without a warmup stagger."""
    launch = asyncio.Event()

    async def attempt(index):
        await launch.wait()
        start = monotonic()
        value = await call(index)
        return value, (monotonic() - start) * 1000

    queued = [asyncio.create_task(attempt(index)) for index in range(count)]
    start = monotonic()
    launch.set()
    return await asyncio.gather(*queued), monotonic() - start


def measured(results, seconds):
    counts = Counter(str(r.status_code) for r, _ in results)
    return {
        "requests": len(results),
        "statuses": dict(sorted(counts.items())),
        "requests_per_second": round(len(results) / seconds, 2),
        "unexpected_error_fraction": sum(r.status_code >= 500 for r, _ in results) / len(results),
        **latency([ms for _, ms in results]),
    }


def test_p13_t04_real_http_concurrency_and_explicit_rate_fence(workflow_database, record_property):
    db = workflow_database
    goal = create_workflow_goal(db)

    async def exercise():
        evidence = {}
        params, bearer = {"project_id": str(db.project_a)}, workflow_auth(db)
        async with loopback(db) as client:
            base = f"/api/v1/goals/{goal}/workflow"
            assert (await client.get(base, params=params, headers=bearer)).status_code == 200
            for concurrency in (1, 10, 20, 50):
                start, all_rows, seconds = process_time(), [], 0.0

                async def request(_):
                    return await client.get(base, params=params, headers=bearer)

                async with monitor(db) as peaks:
                    for _ in range(3):
                        results, elapsed = await wave(concurrency, request)
                        all_rows.extend(results)
                        seconds += elapsed
                assert all(
                    row.status_code == 200 and row.json()["goal_id"] == str(goal)
                    for row, _ in all_rows
                )
                evidence[str(concurrency)] = {
                    **measured(all_rows, seconds),
                    **peaks,
                    **usage(start),
                }
        async with loopback(db, actor_limit=4) as client:
            results, seconds = await wave(10, lambda _: client.get("/api/v1/me", headers=bearer))
            assert Counter(result.status_code for result, _ in results) == {200: 4, 429: 6}
            assert all(
                result.json()["code"] == "RATE_LIMITED"
                for result, _ in results
                if result.status_code == 429
            )
            evidence["rate_limit_probe"] = measured(results, seconds)
        return evidence

    evidence = asyncio.run(exercise())
    record_property("http_real_loopback", evidence)
    record_property(
        "harness_machine",
        {
            "system": platform.system(),
            "architecture": platform.machine(),
            "logical_cpus": os.cpu_count(),
        },
    )
    record_property("transport", "loopback_uvicorn_authenticated_read_no_tls_edge")


@pytest.mark.gate("P13-T11")
def test_p13_t04_temporal_pressure_admission_cap_and_exact_retry(
    workflow_database,
    temporal_address,
    record_property,
):
    db = workflow_database

    async def run():
        client = await Client.connect(temporal_address, identity="p13-synthetic-capacity")
        bridge = create_async_engine(
            db.relay.url(), hide_parameters=True, pool_size=2, max_overflow=0
        )
        worker = create_async_engine(
            db.worker.url(), hide_parameters=True, pool_size=5, max_overflow=0
        )
        bearer = workflow_auth(db)
        table = {}
        try:
            async with loopback(db) as api, asyncio.timeout(150):

                async def draft():
                    r = await api.post(
                        "/api/v1/intent-drafts",
                        headers=bearer,
                        json={
                            "project_id": str(db.project_a),
                            "owner_words": "Review my demo repo, do not deploy.",
                        },
                    )
                    assert r.status_code == 201, r.status_code
                    return {
                        "project_id": str(db.project_a),
                        "draft_id": r.json()["id"],
                        "expected_version": r.json()["version"],
                    }

                async def commit(body, key):
                    return await api.post(
                        "/api/v1/goals", headers={**bearer, "Idempotency-Key": key}, json=body
                    )

                for count in (1, 5, 20, 50):
                    drafts = [await draft() for _ in range(count)]
                    extra = await draft() if count == PROJECT_OUTSTANDING_CAP else None
                    keys = [str(uuid4()) for _ in drafts]
                    start = process_time()
                    async with monitor(db) as peaks:
                        committed, write_seconds = await wave(
                            count,
                            lambda n, bodies=tuple(drafts), idem=tuple(keys): commit(
                                bodies[n], idem[n]
                            ),
                        )
                        assert all(row.status_code == 202 for row, _ in committed)
                        ids = [UUID(row.json()["goal_id"]) for row, _ in committed]
                        assert len(set(ids)) == count
                        if extra:
                            rejected = await commit(extra, str(uuid4()))
                            assert (rejected.status_code, rejected.json()["code"]) == (
                                429,
                                "GOAL_ADMISSION_FULL",
                            )
                            exact = await commit(drafts[0], keys[0])
                            assert (
                                exact.status_code == 202 and UUID(exact.json()["goal_id"]) == ids[0]
                            )
                            assert sql(
                                db,
                                "SELECT status FROM conversation.intent_drafts WHERE id=%s",
                                extra["draft_id"],
                            ) == [("DRAFT",)]
                        queue = "p13-capacity-" + uuid4().hex
                        relay = Relay(bridge, client, queue)
                        start_dispatch = monotonic()
                        for _ in ids:
                            assert await relay.deliver_one() == "DELIVERED"
                        handles = [client.get_workflow_handle(workflow_id(goal)) for goal in ids]
                        admitted = await asyncio.gather(*(handle.describe() for handle in handles))
                        assert all(
                            item.status == WorkflowExecutionStatus.RUNNING for item in admitted
                        )
                        assert sql(
                            db,
                            "SELECT count(*) FROM goals.goals WHERE id=ANY(%s::uuid[]) AND status='COMMITTED'",
                            ids,
                        ) == [(count,)]
                        launch_seconds = monotonic() - start_dispatch
                        # No separate observer consumer is running, but real
                        # planner intents still reach the bounded diagnostic queue.
                        shadow = ShadowProducer(worker, capacity=4) if count == 50 else None
                        async with build_worker(
                            client, GoalActivities(worker, shadow=shadow), task_queue=queue
                        ):

                            async def completed(index, runs=tuple(handles)):
                                return await runs[index].result()

                            workflows, done_seconds = await wave(count, completed)
                        assert all(status == "COMPLETED" for status, _ in workflows)
                        if shadow:
                            assert (
                                shadow.queue.qsize() == 4
                                and shadow.dropped > 0
                                and shadow.accepted == 0
                            )
                        timing = sql(
                            db,
                            """
                            SELECT EXTRACT(epoch FROM (min(a.started_at)-g.created_at))*1000,
                                count(a.id)
                            FROM goals.goals g JOIN tasks.task_attempts a ON a.goal_id=g.id
                            WHERE g.id=ANY(%s::uuid[]) GROUP BY g.id
                        """,
                            ids,
                        )
                        assert len(timing) == count and all(
                            wait >= 0 and attempts == 2 for wait, attempts in timing
                        )
                    table[str(count)] = {
                        "manifest_workflows": count,
                        "queued_before_worker": count,
                        "admission": measured(committed, write_seconds),
                        "settled_workflow_latency": latency([ms for _, ms in workflows]),
                        "commit_to_first_attempt_latency": latency(
                            [float(wait) for wait, _ in timing]
                        ),
                        "workflow_throughput_per_second": round(count / done_seconds, 2),
                        "relay_admission_seconds": round(launch_seconds, 3),
                        "workflow_errors": 0,
                        "offline_observer": (
                            {
                                "retained_intents": shadow.queue.qsize(),
                                "dropped_intents": shadow.dropped,
                            }
                            if shadow
                            else None
                        ),
                        **peaks,
                        **usage(start),
                    }
                    if extra:
                        admitted = await commit(extra, str(uuid4()))
                        assert admitted.status_code == 202, "a terminal goal must free a slot"
            return table
        finally:
            await asyncio.gather(bridge.dispose(), worker.dispose())

    record_property("temporal_pressure", asyncio.run(run()))
    record_property("outstanding_project_cap", PROJECT_OUTSTANDING_CAP)
    record_property("saturated_exact_replay_stable", True)
    record_property("sandbox_workloads_separate", True)


def test_p13_t04_real_docker_sandbox_cap_and_cleanup(docker, monkeypatch, record_property):
    async def seal():
        sandbox = await launcher.DockerSandbox.build()
        origin = launcher._engine
        create = sandbox._create
        slots = set()
        peak = 0
        saturated = asyncio.Event()

        async def observed_create(spec, expires, check):
            nonlocal peak
            ident = await create(spec, expires, check)
            slots.add(ident)
            peak = max(peak, len(slots))
            assert peak <= launcher.SANDBOX_SLOTS
            if peak == launcher.SANDBOX_SLOTS:
                saturated.set()
            return ident

        async def observed_engine(*args, **kw):
            # Observe four real creates before attach; on an error the original
            # launcher still owns every known ID and runs its cleanup.
            if args[:1] == ("start",):
                await asyncio.wait_for(saturated.wait(), timeout=4)
            result = await origin(*args, **kw)
            if args[:2] == ("rm", "--force"):
                slots.discard(args[2])
            return result

        monkeypatch.setattr(sandbox, "_create", observed_create)
        monkeypatch.setattr(launcher, "_engine", observed_engine)
        specs = [fixture_spec(image_digest=sandbox.image_digest) for _ in range(6)]
        runs, elapsed = await wave(len(specs), lambda index: sandbox.run(specs[index]))
        assert peak == launcher.SANDBOX_SLOTS and not slots
        assert all(
            report.baseline_exit_code == 1 and report.post_exit_code == 0 for report, _ in runs
        )
        for spec in specs:
            assert not await origin(
                "ps", "--all", "--filter", f"name=^/{launcher._name(spec)}$", "--format", "{{.ID}}"
            )
        return {
            "runs": len(runs),
            "peak_real_containers": peak,
            "remaining": len(slots),
            "seconds": round(elapsed, 3),
        }

    record_property("sealed_sandbox", asyncio.run(seal()))


def test_p13_t04_model_reservation_cost_and_concurrency_backpressure(
    workflow_database, record_property
):
    db = workflow_database

    async def pressure():
        engine = create_async_engine(
            db.gateway.url(), hide_parameters=True, pool_size=4, max_overflow=0
        )
        budget = UsageLedger(engine, budget_minor=1250, concurrency=4)
        caller = Caller("conversation", "conversation", "1")
        scopes = [uuid4() for _ in range(10)]

        async def reserve(n):
            try:
                return await budget.reserve(
                    db.project_a, scopes[n], "intent_draft", caller, A, 1200
                )
            except (BudgetDenied, CapacityBusy):
                return None

        try:
            requests, _ = await wave(len(scopes), reserve)
            grants = [(n, ident) for n, (ident, _) in enumerate(requests) if ident]
            assert len(grants) == 4
            assert sql(
                db, "SELECT count(*) FROM model_gateway.model_usage WHERE result='pending'"
            ) == [(4,)]
            for _, ident in grants:
                await budget.settle(ident, "ok", 1, 1200)
            for index, _ in grants:
                assert await reserve(index) is None
            others = [n for n, (ident, _) in enumerate(requests) if ident is None]
            fresh = await reserve(others[0])
            assert fresh is not None
            await budget.settle(fresh, "ok", 1, 1200)
            assert sql(
                db, "SELECT count(*) FROM model_gateway.model_usage WHERE result='pending'"
            ) == [(0,)]
        finally:
            await engine.dispose()

    asyncio.run(pressure())
    record_property("contended_reservations", 10)
    record_property("concurrent_model_reservation_cap", 4)
    record_property("per_scope_budget_minor", 1250)
    record_property("live_provider_calls", 0)
