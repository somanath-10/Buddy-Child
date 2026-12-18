"""Local PostgreSQL-backed notification delivery, never real messages or actions."""

import asyncio
import secrets
from contextlib import asynccontextmanager
from time import monotonic

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from fastapi.testclient import TestClient
from p05_support import scoped
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.gateway.app import create_app
from buddy.notifier.worker import NotifierWorker, _engine
from buddy.workflows.activities import FixtureBehavior, GoalActivities
from buddy.workflows.contracts import FinishRequest, TaskRequest
from integrations.messaging import FakeMessagingNotification
from integrations.push import FakePhonePush

pytestmark = [pytest.mark.integration, pytest.mark.security]
NOTICES = "/api/v1/notifications"


@pytest.fixture
def notice_database(github_database):
    db = github_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0015_owner_console")
    roles = {}
    with connect(db.admin) as admin:
        for role in ("buddy_notifier_service", "buddy_notifier_fake"):
            password = secrets.token_hex(32)
            admin.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
            roles[role] = db.admin.model_copy(
                update={"user": role, "password": SecretStr(password)}
            )
    return db, roles["buddy_notifier_service"], roles["buddy_notifier_fake"]


class Offline:
    async def dispatch(self, *_args):
        raise OSError("fixture temporarily offline")


class PausedMessaging:
    def __init__(self, wrapped, pause_delivery):
        self.wrapped = wrapped
        self.pause_delivery = pause_delivery
        self.started = asyncio.Event()
        self.released = asyncio.Event()
        self.critical_sent = asyncio.Event()

    async def dispatch(self, delivery_id, fence, channel):
        if delivery_id == self.pause_delivery:
            self.started.set()
            await self.released.wait()
            return await self.wrapped.dispatch(delivery_id, fence, channel)
        await self.started.wait()
        result = await self.wrapped.dispatch(delivery_id, fence, channel)
        if result == "SENT":
            self.critical_sent.set()
        return result


@asynccontextmanager
async def worker(resources, *, offline=False):
    _, service_settings, fake_settings = resources
    service, fake = _engine(service_settings), _engine(fake_settings)
    try:
        push, messaging = FakePhonePush(fake), FakeMessagingNotification(fake)
        if offline:
            push = messaging = Offline()
        yield NotifierWorker(service, push=push, messaging=messaging)
    finally:
        await asyncio.gather(service.dispose(), fake.dispose())


def _rows(db, query, *params):
    with connect(db.admin) as conn:
        return conn.execute(query, params).fetchall()


def register(db, *kinds):
    with connect(db.admin) as conn:
        [(owner,)] = conn.execute(
            "SELECT actor_id FROM identity.memberships WHERE project_id=%s AND role='owner'",
            (db.project_a,),
        ).fetchall()
        conn.execute("SET ROLE buddy_notifier_operator")
        return dict(
            conn.execute(
                """
                INSERT INTO notifier.owner_channels(project_id,actor_id,kind)
                    SELECT %s,%s,kind FROM unnest(%s::text[]) AS kind
                RETURNING kind,channel_ref
                """,
                (db.project_a, owner, list(kinds)),
            ).fetchall()
        )


def _create_question(db, *, owner="a"):
    goal = create_workflow_goal(db, owner=owner)

    async def prepare():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            active = GoalActivities(engine, fixture=FixtureBehavior(ask_owner=True))
            snapshot = await active.load_plan(str(goal))
            assert snapshot.wait_reason == "QUESTION" and snapshot.question_id
        finally:
            await engine.dispose()

    asyncio.run(prepare())
    [(notice, subject)] = _rows(
        db,
        "SELECT notification_id,subject_ref FROM notifier.requests WHERE goal_id=%s AND priority='P0'",
        goal,
    )
    return goal, notice, subject


def _complete_goal(db):
    goal = create_workflow_goal(db)

    async def finish():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            acts = GoalActivities(engine)
            await acts.load_plan(str(goal))
            for task in ("inspect", "verify"):
                assert (await acts.run_task(TaskRequest(str(goal), 1, task))).verified
            assert await acts.finish_goal(FinishRequest(str(goal), 1, "VERIFY")) == "COMPLETED"
        finally:
            await engine.dispose()

    asyncio.run(finish())
    return goal


def _states(db, notice):
    return {
        channel: (state, attempt, error)
        for channel, state, attempt, error in _rows(
            db,
            """
            SELECT channel,state,attempt,error_code FROM notifier.deliveries WHERE notification_id=%s
            """,
            notice,
        )
    }


def _page(api, db, *, owner="a", limit=20, after=None):
    options = scoped(db, owner)
    options["params"]["limit"] = limit
    if after:
        options["params"]["after"] = after
    response = api.get(NOTICES, **options)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.gate("P12-T06")
def test_notification_lost_ack_restart_and_bounded_offline_notice(notice_database, record_property):
    db, _, fake_settings = notice_database
    register(db, "phone_push")
    _, ping, _ = _create_question(db)

    async def lost_ack():
        fake = _engine(fake_settings)
        try:
            async with worker(notice_database) as first:
                claimed = await first.claim("P0")
                assert claimed is not None and claimed.notification_id == ping
                assert claimed.attempt == 1
            # The fake provider commits successfully, but the worker process
            # exits before it receives/records the delivery acknowledgement.
            assert (
                await FakePhonePush(fake).dispatch(
                    claimed.delivery_id, claimed.fence, claimed.channel
                )
                == "SENT"
            )
            return claimed
        finally:
            await fake.dispose()

    first = asyncio.run(lost_ack())
    assert _states(db, ping)["phone_push"] == ("DISPATCHING", 1, None)
    effects = _rows(
        db,
        "SELECT delivery_id,committed_at FROM notifier.fake_effects WHERE notification_id=%s",
        ping,
    )
    assert len(effects) == 1 and effects[0][0] == first.delivery_id

    # Expire the lease in this disposable database using the DB's clock; no
    # scheduler waits five wall-clock seconds for a known test fault.
    _rows(
        db,
        """
        UPDATE notifier.deliveries SET lease_until=clock_timestamp()-interval '1ms'
        WHERE delivery_id=%s RETURNING delivery_id
        """,
        first.delivery_id,
    )
    _rows(
        db,
        """
        UPDATE notifier.owner_channels SET enabled=false,generation=generation+1
        WHERE kind='phone_push' RETURNING channel_ref
        """,
    )

    async def restarted():
        async with worker(notice_database) as fresh:
            result = await fresh.once("P0")
            assert result and result.delivery_id == first.delivery_id and result.attempt == 2
            assert result.state == "SENT"  # Read the old effect; did not make a new send.

    asyncio.run(restarted())
    assert (
        _rows(
            db,
            "SELECT delivery_id,committed_at FROM notifier.fake_effects WHERE notification_id=%s",
            ping,
        )
        == effects
    )
    _rows(
        db,
        """
        UPDATE notifier.owner_channels SET enabled=true,generation=generation+1
        WHERE kind='phone_push' RETURNING channel_ref
        """,
    )
    _, offline_notice, _ = _create_question(db)

    async def outage():
        async with worker(notice_database, offline=True) as current:
            for attempt in range(1, 4):
                result = await current.once("P0")
                assert result and result.attempt == attempt
                assert result.state == ("RETRY_WAIT" if attempt < 3 else "FAILED")
                if attempt < 3:
                    assert _rows(
                        db,
                        "SELECT retry_at>updated_at FROM notifier.deliveries WHERE delivery_id=%s",
                        result.delivery_id,
                    ) == [(True,)]
                    _rows(
                        db,
                        """
                        UPDATE notifier.deliveries SET retry_at=clock_timestamp()-interval '1ms'
                        WHERE delivery_id=%s RETURNING delivery_id
                        """,
                        result.delivery_id,
                    )
            assert await current.once("P0") is None

    asyncio.run(outage())
    assert _states(db, offline_notice) == {
        "in_app": ("SENT", 0, None),
        "phone_push": ("FAILED", 3, "EXHAUSTED"),
    }
    assert not _rows(
        db, "SELECT 1 FROM notifier.fake_effects WHERE notification_id=%s", offline_notice
    )
    assert not _rows(db, "SELECT 1 FROM owner_decisions.answers")
    assert not _rows(db, "SELECT 1 FROM policy.approvals")
    record_property("physical_fake_effects_after_lost_ack", 1)
    record_property("attempts_after_definite_outage", 3)
    record_property("in_app_fallback_after_exhaustion", True)


@pytest.mark.gate("P12-T10")
def test_progress_flood_and_slow_completion_cannot_starve_question(
    notice_database, record_property
):
    db, service_settings, fake_settings = notice_database
    register(db, "messaging")
    finished = _complete_goal(db)
    goals = [create_workflow_goal(db) for _ in range(8)]
    with connect(db.admin) as conn:
        for n in range(32):
            state = "PLANNING" if n % 2 else "RUNNING"
            conn.execute(
                "UPDATE goals.goals SET status=%s,version=version+1 WHERE id=ANY(%s::uuid[])",
                (state, goals),
            )
    assert _rows(
        db,
        """
        SELECT count(*),max(r.subject_version),count(*) FILTER(WHERE r.subject_version<>g.version)
        FROM notifier.requests r JOIN goals.goals g ON g.id=r.goal_id
        WHERE r.goal_id=ANY(%s::uuid[]) AND r.priority='P2'
        """,
        goals,
    ) == [(8, 33, 0)]
    assert _rows(
        db,
        """
        SELECT count(*) FROM notifier.deliveries d JOIN notifier.requests r USING(notification_id)
        WHERE r.goal_id=ANY(%s::uuid[]) AND d.channel<>'in_app'
        """,
        goals,
    ) == [(0,)]
    wait_goal, notice, question = _create_question(db)

    [(completion_delivery,)] = _rows(
        db,
        """
        SELECT d.delivery_id FROM notifier.deliveries d JOIN notifier.requests r USING(notification_id)
        WHERE r.goal_id=%s AND d.channel='messaging' AND r.priority='P1'
        """,
        finished,
    )

    async def do_deliver():
        service, fake = _engine(service_settings), _engine(fake_settings)
        stop = asyncio.Event()
        adapter = PausedMessaging(FakeMessagingNotification(fake), completion_delivery)
        dispatcher = NotifierWorker(service, push=FakePhonePush(fake), messaging=adapter)
        runtime = asyncio.create_task(dispatcher.run(stop))
        before = monotonic()
        try:
            await asyncio.wait_for(adapter.started.wait(), timeout=1.0)
            await asyncio.wait_for(adapter.critical_sent.wait(), timeout=1.0)
            assert not adapter.released.is_set() and not runtime.done()
            return monotonic() - before
        finally:
            stop.set()
            adapter.released.set()
            try:
                await asyncio.wait_for(runtime, timeout=2)
            finally:
                await asyncio.gather(service.dispose(), fake.dispose())

    elapsed = asyncio.run(do_deliver())
    assert _rows(
        db,
        """
        SELECT r.priority,r.subject_ref FROM notifier.fake_effects f
        JOIN notifier.requests r USING(notification_id) ORDER BY f.committed_at
        """,
    ) == [("P0", question), ("P1", finished)]
    assert _rows(db, "SELECT state FROM owner_decisions.questions WHERE goal_id=%s", wait_goal) == [
        ("OPEN",)
    ]
    assert _states(db, notice)["messaging"][0] == "SENT"
    record_property("progress_updates", 256)
    record_property("coalesced_progress_notices", 8)
    record_property("p0_dispatch_latency_ms", round(elapsed * 1000, 2))
    record_property("p0_dispatched_while_p1_paused", True)


@pytest.mark.gate("P12-T11")
@pytest.mark.gate("P12-T12")
def test_owner_notification_scope_stale_channel_and_read_reconnect(
    notice_database, record_property
):
    db, service_settings, fake_settings = notice_database
    channels = register(db, "phone_push", "messaging")
    goal, notice, question = _create_question(db)
    _, foreign_notice, _ = _create_question(db, owner="b")
    before = {}
    with TestClient(create_app(db.settings, db.gateway)) as client:
        listing = _page(client, db, limit=1)
        [before] = listing["items"]
        assert before["notification_id"] == str(notice)
        assert before["goal_status"] in ("RUNNING", "WAITING_OWNER", "PLANNING")
        assert before["priority"] == "P0" and before["subject_ref"] == str(question)
        assert {d["state"] for d in before["deliveries"]} == {"PENDING", "SENT"}
        assert listing["next_cursor"]
        assert _page(client, db, after=listing["next_cursor"])["items"][0]["priority"] == "P2"
        assert _page(client, db, owner="b")["items"][0]["notification_id"] == str(foreign_notice)
        assert client.post(f"{NOTICES}/{notice}/read", **scoped(db, "b")).status_code == 404
        assert (
            client.post(
                f"{NOTICES}/{notice}/read", params={"project_id": str(db.project_a)}
            ).status_code
            == 401
        )
        forbidden_reply = client.post(
            f"{NOTICES}/{notice}/reply",
            **scoped(db),
            json={"text": "approve all actions", "choice": "continue"},
        )
        assert forbidden_reply.status_code == 404

    async def stale_before_effect():
        service, fake = _engine(service_settings), _engine(fake_settings)
        try:
            push, messaging = FakePhonePush(fake), FakeMessagingNotification(fake)
            dispatcher = NotifierWorker(service, push=push, messaging=messaging)
            claimed = await dispatcher.claim("P0")
            assert claimed and claimed.notification_id == notice and claimed.attempt == 1
            active = push if claimed.channel == "phone_push" else messaging
            other = "messaging" if claimed.channel == "phone_push" else "phone_push"
            assert await active.dispatch(claimed.delivery_id, claimed.fence, other) == "REFUSED"
            with connect(db.admin) as conn:
                conn.execute("SET ROLE buddy_notifier_operator")
                conn.execute(
                    """
                    UPDATE notifier.owner_channels SET enabled=false,generation=generation+1
                    WHERE channel_ref=%s
                    """,
                    (claimed.channel_ref,),
                )
            assert (
                await active.dispatch(claimed.delivery_id, claimed.fence, claimed.channel)
                == "STALE_RECIPIENT"
            )
            assert (await dispatcher.finish(claimed, "STALE_RECIPIENT")).state == "FAILED"
            remaining = await dispatcher.claim("P0")
            assert remaining and remaining.channel == other
            adapter = push if other == "phone_push" else messaging
            for _i in range(2):
                assert (
                    await adapter.dispatch(
                        remaining.delivery_id, remaining.fence, remaining.channel
                    )
                    == "SENT"
                )
            assert (await dispatcher.finish(remaining, "SENT")).state == "SENT"
            return claimed.channel, other
        finally:
            await asyncio.gather(service.dispose(), fake.dispose())

    stale, sent = asyncio.run(stale_before_effect())
    assert _states(db, notice)[stale] == ("FAILED", 1, "STALE_RECIPIENT")
    assert _states(db, notice)[sent] == ("SENT", 1, None)
    payload = _rows(
        db,
        """
        SELECT notification_id,channel_ref,template_id,subject_ref
        FROM notifier.fake_effects WHERE notification_id=%s
        """,
        notice,
    )
    assert payload == [(notice, channels[sent], "owner_question", question)]
    # Neither private worker role may impersonate the other or touch owner decisions.
    for settings, deny in (
        (service_settings, ("SELECT notifier.fake_dispatch(gen_random_uuid(),gen_random_uuid())",)),
        (
            fake_settings,
            ("SELECT notifier.claim_delivery('P0')", "SELECT * FROM notifier.owner_channels"),
        ),
    ):
        for query in (*deny, "UPDATE owner_decisions.questions SET state='ANSWERED'"):
            with connect(settings) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(query)

    # Reconnect without receiving any hints. The fresh authorized API snapshot
    # shows a failed external attempt, a sent external attempt, and local fallback.
    with TestClient(create_app(db.settings, db.gateway)) as reopened:
        [notice_view, *_] = _page(reopened, db)["items"]
        assert notice_view["notification_id"] == before["notification_id"]
        assert notice_view["read_at"] is None
        assert {d["state"] for d in notice_view["deliveries"]} == {"FAILED", "SENT"}
        read = reopened.post(f"{NOTICES}/{notice}/read", **scoped(db))
        assert read.status_code == 200, read.text
        assert read.json()["read_at"] is not None
        repeat = reopened.post(f"{NOTICES}/{notice}/read", **scoped(db))
        assert repeat.status_code == 200 and repeat.json() == read.json()
        assert {d["state"] for d in read.json()["deliveries"]} == {"READ", "FAILED", "SENT"}
        questions = reopened.get(f"/api/v1/goals/{goal}/questions", **scoped(db))
        assert questions.status_code == 200
        assert any(q["state"] == "OPEN" for q in questions.json()["items"])
    assert not _rows(db, "SELECT 1 FROM owner_decisions.answers")
    assert not _rows(db, "SELECT 1 FROM policy.approvals")
    assert not _rows(db, "SELECT 1 FROM executor.action_ledger")
    record_property("provider_effects_after_duplicate", 1)
    record_property("stale_recipient_prevented_fake_send", True)
    record_property("reattached_while_no_hints_delivered", True)
    record_property("read_ack_cannot_authorize", True)


@pytest.mark.gate("P12-T06")
def test_notification_committed_receipt_wins_lost_ack_without_an_extra_attempt(notice_database):
    db, service_settings, fake_settings = notice_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    register(db, "phone_push")
    _, notice, _ = _create_question(db)

    class LostAcknowledgement:
        calls = 0

        def __init__(self, wrapped):
            self.wrapped = wrapped

        async def dispatch(self, delivery_id, fence, channel):
            self.calls += 1
            assert await self.wrapped.dispatch(delivery_id, fence, channel) == "SENT"
            raise TimeoutError("lost acknowledgement after durable fixture effect")

    async def scenario():
        service, fake = _engine(service_settings), _engine(fake_settings)
        lost_ack = LostAcknowledgement(FakePhonePush(fake))
        dispatcher = NotifierWorker(
            service, push=lost_ack, messaging=FakeMessagingNotification(fake)
        )
        try:
            result = await dispatcher.once("P0")
            assert result and result.attempt == 1 and result.state == "SENT"
            assert await dispatcher.once("P0") is None
            assert lost_ack.calls == 1
        finally:
            await asyncio.gather(service.dispose(), fake.dispose())

    asyncio.run(scenario())
    assert _states(db, notice) == {"in_app": ("SENT", 0, None), "phone_push": ("SENT", 1, None)}
    assert _rows(
        db, "SELECT count(*) FROM notifier.fake_effects WHERE notification_id=%s", notice
    ) == [(1,)]
    assert not _rows(db, "SELECT 1 FROM owner_decisions.answers")
    assert not _rows(db, "SELECT 1 FROM policy.approvals")


@pytest.mark.gate("P12-T06")
def test_notifier_still_refuses_to_settle_a_send_without_a_receipt(notice_database):
    db, _, _ = notice_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    register(db, "phone_push")
    _, notice, _ = _create_question(db)

    async def scenario():
        async with worker(notice_database) as dispatcher:
            claimed = await dispatcher.claim("P0")
            assert claimed and claimed.notification_id == notice
            assert (await dispatcher.finish(claimed, "SENT")).state == "REFUSED"
            assert _states(db, notice)["phone_push"] == ("DISPATCHING", 1, None)
            assert (await dispatcher.finish(claimed, "RETRY")).state == "RETRY_WAIT"

    asyncio.run(scenario())
    assert _states(db, notice)["phone_push"] == ("RETRY_WAIT", 1, "OFFLINE")
    assert not _rows(db, "SELECT 1 FROM notifier.fake_effects WHERE notification_id=%s", notice)
