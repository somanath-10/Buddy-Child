"""Fixed-local protected target contention and P0 notification priority."""

import asyncio
from collections import Counter
from time import monotonic

import pytest
from conftest import connect, create_workflow_goal
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p08.test_executor import Observed
from p08_support import publication
from p12.test_notifications import PausedMessaging, _complete_goal, _create_question, register
from p12.test_notifications import notice_database as notice_database
from sqlalchemy import text

from buddy.notifier.worker import NotifierWorker, _engine
from buddy.policy.canonical import parse_action
from buddy.policy.engine import Outcome, evaluate, load_context
from executor import resource_claims
from integrations.messaging import FakeMessagingNotification
from integrations.provider_types import FakeMode
from integrations.push import FakePhonePush

pytestmark = [pytest.mark.gate("P13-T11"), pytest.mark.integration, pytest.mark.load]


def sql(db, query, *params):
    with connect(db.admin) as conn:
        return conn.execute(query, params).fetchall()


def test_p13_t11_exact_fenced_targets_at_pressure(
    github_database, encrypted_blobs, record_property
):
    db = github_database
    git = Observed(db, FakeMode.COMMIT_THEN_TIMEOUT)

    async def race():
        async with asyncio.timeout(45), publication(db, encrypted_blobs, github=git) as system:
            first, other = await system.create(), await system.create()
            left = await system.propose(first, approve=True)
            right = await system.propose(other, approve=True)
            a, b = [parse_action(system.preview(key)["action"]) for key in (left, right)]
            assert a.payload.operation == b.payload.operation == "github.publish_branch"
            assert a.payload.target_id != b.payload.target_id
            assert await system.executor.execute(str(left)) == "UNKNOWN"
            # This second approved action cannot borrow the in-flight branch or SQL fence.
            candidate = b.model_dump()
            candidate["payload"].update(branch=a.payload.branch, commit_sha="0" * 40)
            collision = parse_action(candidate)
            target = collision.payload.target_id
            assert target == a.payload.target_id

            async def contender():
                async with system.executor.engine.begin() as conn:
                    ctx = await load_context(conn, collision)
                    assert evaluate(collision, ctx).outcome is Outcome.DENY
                    await resource_claims.lock_target(conn, target)
                    assert await resource_claims.acquire(conn, target, right) is None

            start = monotonic()
            pending = await asyncio.gather(
                contender(),
                *(system.executor.execute(str(left)) for _ in range(8)),
            )
            assert pending == [None, *(["UNKNOWN"] * 8)]
            contention_ms = (monotonic() - start) * 1000
            assert Counter(entry[0] for entry in git.sends) == {str(left): 1}
            # A true independent target can dispatch while the first is still UNKNOWN.
            assert await system.executor.execute(str(right)) == "UNKNOWN"
            assert Counter(entry[0] for entry in git.sends) == {str(left): 1, str(right): 1}
            assert await asyncio.gather(
                system.executor.reconcile(str(left)),
                system.executor.reconcile(str(right)),
            ) == ["SUCCEEDED", "SUCCEEDED"]
            assert sql(
                db,
                """
                SELECT count(*),count(DISTINCT target_key)
                FROM fake_provider.github_effects WHERE operation='github.publish_branch'
            """,
            ) == [(2, 2)]
            assert sql(db, "SELECT count(*) FROM executor.resource_claims") == [(0,)]
            return contention_ms

    record_property("concurrent_contention_elapsed_ms", round(asyncio.run(race()), 2))
    record_property("same_target_unauthorized_contenders", 1)
    record_property("same_action_redeliveries", 8)
    record_property("independent_synthetic_targets", 2)
    record_property("fake_effects_per_exact_action", 1)
    record_property("duplicate_or_unauthorized_fake_effects", 0)


def test_p13_t11_p0_while_progress_coalesces_and_p1_waits(notice_database, record_property):
    db, service_settings, fake_settings = notice_database
    register(db, "messaging")
    completion = _complete_goal(db)
    goals = [create_workflow_goal(db) for _ in range(12)]
    with connect(db.admin) as conn:
        for idx in range(40):
            # Only condition/transition stimulus is injected: actual DB triggers
            # and the dedicated fake worker do the notification work.
            conn.execute(
                "UPDATE goals.goals SET status=%s,version=version+1 WHERE id=ANY(%s::uuid[])",
                ("PLANNING" if idx % 2 else "RUNNING", goals),
            )
    assert sql(
        db,
        """
        SELECT count(*),max(subject_version) FROM notifier.requests
        WHERE goal_id=ANY(%s::uuid[]) AND priority='P2'
    """,
        goals,
    ) == [(12, 41)]
    questioned, notice, ref = _create_question(db)
    [(delivery,)] = sql(
        db,
        """
        SELECT d.delivery_id FROM notifier.deliveries d JOIN notifier.requests r USING(notification_id)
        WHERE r.goal_id=%s AND r.priority='P1' AND d.channel='messaging'
    """,
        completion,
    )

    async def pressure():
        service, fake = _engine(service_settings), _engine(fake_settings)
        stop = asyncio.Event()
        held = PausedMessaging(FakeMessagingNotification(fake), delivery)
        worker = NotifierWorker(service, push=FakePhonePush(fake), messaging=held)
        # Measure steady ready-worker dispatch, not cold authentication or pool
        # creation. Record that separately without weakening the P0 deadline.
        warm_start = monotonic()

        async def warm(engine, role):
            async with engine.connect() as one, engine.connect() as two:
                assert await one.scalar(text("SELECT current_user")) == role
                assert await two.scalar(text("SELECT current_user")) == role

        task = None
        try:
            async with asyncio.timeout(5):
                await asyncio.gather(
                    warm(service, "buddy_notifier_service"),
                    warm(fake, "buddy_notifier_fake"),
                )
            ready_ms = (monotonic() - warm_start) * 1000
            start = monotonic()
            task = asyncio.create_task(worker.run(stop))
            async with asyncio.timeout(1):
                await held.started.wait()
                await held.critical_sent.wait()
            assert not held.released.is_set() and not task.done()
            return (monotonic() - start) * 1000, ready_ms
        finally:
            stop.set()
            held.released.set()
            try:
                if task is not None:
                    await asyncio.wait_for(task, 3)
            finally:
                await asyncio.gather(service.dispose(), fake.dispose())

    duration, ready_ms = asyncio.run(pressure())
    assert sql(
        db,
        """
        SELECT r.priority,r.subject_ref FROM notifier.fake_effects f
        JOIN notifier.requests r USING(notification_id) ORDER BY f.committed_at
    """,
    ) == [("P0", ref), ("P1", completion)]
    assert sql(db, "SELECT state FROM owner_decisions.questions WHERE goal_id=%s", questioned) == [
        ("OPEN",)
    ]
    assert sql(
        db,
        "SELECT state FROM notifier.deliveries WHERE notification_id=%s AND channel='messaging'",
        notice,
    ) == [("SENT",)]
    record_property("in_app_progress_events", 480)
    record_property("coalesced_progress_notices", 12)
    record_property("dedicated_p0_target_ms", 1000)
    record_property("p0_dispatch_under_pressure_ms", round(duration, 2))
    record_property("cold_notifier_pool_readiness_ms", round(ready_ms, 2))
    record_property("p0_dispatched_before_p1_release", True)
