"""P12 SQL authorization, atomic capture, and scoped acknowledgement."""

import asyncio
import json
import secrets
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, create_workflow_goal
from jsonschema import Draft202012Validator
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.workflows.activities import FixtureBehavior, GoalActivities


@pytest.mark.gate("P12-T09")
@pytest.mark.gate("P12-T11")
@pytest.mark.gate("P12-T12")
@pytest.mark.integration
@pytest.mark.security
def test_atomic_notification_capture_reader_role_and_stale_registration(
    github_database, record_property
):
    db = github_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0014_durable_notifications")
    goal = create_workflow_goal(db)
    with connect(db.admin) as conn:
        [actor] = conn.execute("SELECT actor_id FROM goals.goals WHERE id=%s", (goal,)).fetchone()
        conn.execute("SET LOCAL ROLE buddy_notifier_operator")
        conn.execute(
            "INSERT INTO notifier.owner_channels(project_id,actor_id,kind) VALUES (%s,%s,'phone_push')",
            (db.project_a, actor),
        )

    async def ask():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        try:
            plan = await GoalActivities(engine, fixture=FixtureBehavior(ask_owner=True)).load_plan(
                str(goal)
            )
            assert plan.question_id
            return plan.question_id
        finally:
            await engine.dispose()

    question = asyncio.run(ask())
    page = "SELECT * FROM notifier.owner_page(%s,%s,%s,%s)"
    read = "SELECT notifier.owner_read(%s,%s,%s)"
    with connect(db.gateway) as conn:
        [(p0,), (p2,)] = conn.execute(page, (db.project_a, actor, None, 50)).fetchall()
        assert (p0["priority"], p0["subject_kind"], p0["subject_ref"]) == (
            "P0",
            "owner_question",
            str(question),
        )
        assert p2["priority"] == "P2" and p2["subject_version"] > 1
        schema = json.loads((ROOT / "contracts/notification.schema.json").read_bytes())
        for entry in (p0, p2):
            Draft202012Validator(schema).validate({key: entry[key] for key in schema["required"]})
        notice = p0["notification_id"]
        assert conn.execute(page, (db.project_a, actor, notice, 50)).fetchall() == [(p2,)]
        assert conn.execute(page, (db.project_b, actor, None, 50)).fetchall() == []
        assert conn.execute(read, (db.project_b, actor, notice)).fetchone() == (None,)
        [acked] = conn.execute(read, (db.project_a, actor, notice)).fetchone()
        assert acked["read_at"] is not None
        assert conn.execute(read, (db.project_a, actor, notice)).fetchone() == (acked,)
        assert {d["channel"]: d["state"] for d in acked["deliveries"]} == {
            "in_app": "READ",
            "phone_push": "PENDING",
        }
    with connect(db.admin) as conn:
        assert conn.execute(
            "SELECT state FROM owner_decisions.questions WHERE id=%s", (question,)
        ).fetchone() == ("OPEN",)
        assert conn.execute("SELECT count(*) FROM owner_decisions.answers").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM notifier.outbox").fetchone() == (1,)

    def login(role):
        password = secrets.token_hex(32)
        with connect(db.admin) as conn:
            conn.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
        return db.admin.model_copy(update={"user": role, "password": SecretStr(password)})

    daemon = login("buddy_notifier_service")
    fake = login("buddy_notifier_fake")
    dispatch = "SELECT notifier.fake_dispatch(%s,%s)"
    finish = "SELECT notifier.finish_delivery(%s,%s,%s)"
    with connect(daemon) as conn:
        effect, queue_notice, kind, channel_ref, template, subject, fence, attempt = conn.execute(
            "SELECT * FROM notifier.claim_delivery('P0')"
        ).fetchone()
        assert (str(queue_notice), kind, template, str(subject), attempt) == (
            notice,
            "phone_push",
            "owner_question",
            str(question),
            1,
        )
        assert conn.execute(finish, (effect, fence, "SENT")).fetchone() == ("REFUSED",)
    with connect(fake) as conn:
        assert conn.execute(dispatch, (effect, uuid4())).fetchone() == ("REFUSED",)
    with connect(db.admin) as conn:
        conn.execute("SET LOCAL ROLE buddy_notifier_operator")
        conn.execute(
            "UPDATE notifier.owner_channels SET enabled=false,generation=generation+1 "
            "WHERE channel_ref=%s",
            (channel_ref,),
        )
    with connect(fake) as conn:
        assert conn.execute(dispatch, (effect, fence)).fetchone() == ("STALE_RECIPIENT",)
    with connect(daemon) as conn:
        assert conn.execute(finish, (effect, fence, "STALE_RECIPIENT")).fetchone() == ("FAILED",)
    for role, query in (
        (daemon, "SELECT notifier.fake_dispatch(gen_random_uuid(),gen_random_uuid())"),
        (fake, "SELECT * FROM notifier.claim_delivery('P0')"),
        (fake, "UPDATE policy.action_proposals SET state='APPROVED'"),
        (db.gateway, "SELECT * FROM notifier.requests"),
    ):
        with connect(role) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(query)
    with connect(db.gateway) as conn:
        [final] = conn.execute(read, (db.project_a, actor, notice)).fetchone()
        assert final["read_at"] == acked["read_at"]
        assert {d["channel"]: d["state"] for d in final["deliveries"]} == {
            "in_app": "READ",
            "phone_push": "FAILED",
        }
    with connect(db.admin) as conn:
        assert conn.execute("SELECT count(*) FROM notifier.fake_effects").fetchone() == (0,)
    record_property("priority_zero_created_with_authoritative_question", True)
    record_property("acknowledgement_never_answered_question", True)
    record_property("stale_recipient_effects", 0)
    record_property("unauthorized_sql_denials", 4)
