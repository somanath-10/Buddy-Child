"""P06-T09: exercise actual denies in isolated PostgreSQL, not just mocked checks."""

import pytest
from conftest import connect
from psycopg import sql
from psycopg.errors import InsufficientPrivilege

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P06-T09")]


def test_runtime_cannot_read_or_write_task_state(runtime_database, record_property):
    d = runtime_database
    denied = 0
    with connect(d.admin) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0007_runtime_evidence",
        )
        for role in ("buddy_runtime", "buddy_sandbox"):
            assert db.execute(
                """
                SELECT rolcanlogin, has_database_privilege(rolname,current_database(),'CONNECT'),
                       has_schema_privilege(rolname,'tasks','USAGE')
                FROM pg_roles WHERE rolname=%s
                """,
                (role,),
            ).fetchone() == (False, False, False)
            # Use the admin connection only to assume the existing NOLOGIN identity.
            for statement in (
                "UPDATE tasks.tasks SET status='COMPLETED'",
                "UPDATE tasks.task_attempts SET heartbeat_at=now()",
                "UPDATE tasks.strategy_selections SET strategy_id='test_first'",
                "INSERT INTO tasks.task_results DEFAULT VALUES",
                "SELECT * FROM tasks.runtime_specs",
                "INSERT INTO tasks.runtime_evidence DEFAULT VALUES",
                "SET LOCAL ROLE buddy_workflow_worker",
            ):
                with pytest.raises(InsufficientPrivilege), db.transaction():
                    # SET ROLE authorization uses the session user, not current_user.
                    db.execute(
                        sql.SQL("SET LOCAL SESSION AUTHORIZATION {}").format(sql.Identifier(role))
                    )
                    assert db.execute("SELECT current_user").fetchone() == (role,)
                    db.execute(statement)
                denied += 1
        assert (
            db.execute("""
            SELECT tableowner,rowsecurity FROM pg_tables WHERE schemaname='tasks'
            AND tablename IN ('runtime_specs','runtime_evidence')
        """).fetchall()
            == [("buddy_tasks_owner", True)] * 2
        )
        assert db.execute("SELECT count(*) FROM tasks.task_results").fetchone() == (0,)

    for settings in (d.gateway, d.executor, d.relay, d.provider, d.worker):
        with connect(settings, autocommit=True) as db:
            for name in ("runtime_specs", "runtime_evidence"):
                if settings == d.worker:
                    assert db.execute(f"SELECT * FROM tasks.{name}").fetchall() == []
                else:
                    with pytest.raises(InsufficientPrivilege):
                        db.execute(f"SELECT * FROM tasks.{name}")
                    with pytest.raises(InsufficientPrivilege):
                        db.execute(f"INSERT INTO tasks.{name}(spec_digest) VALUES ('fake')")
                with pytest.raises(InsufficientPrivilege):
                    db.execute(f"UPDATE tasks.{name} SET spec_digest=repeat('1',64)")
                with pytest.raises(InsufficientPrivilege):
                    db.execute(f"DELETE FROM tasks.{name}")
    record_property("physical_runner_and_sandbox_denials", denied)


def test_legacy_verified_fixture_is_not_an_isolated_run(action_database, request):
    """Upgrade a populated P05 schema in place; preserve historical evidence untouched."""
    import asyncio

    from alembic import command
    from alembic.config import Config
    from conftest import ROOT, create_workflow_goal
    from sqlalchemy.ext.asyncio import create_async_engine

    from buddy.workflows.activities import GoalActivities
    from buddy.workflows.contracts import TaskRequest

    d = action_database
    goal = str(create_workflow_goal(d))

    async def historical(*, start):
        engine = create_async_engine(d.worker.url(), hide_parameters=True)
        try:
            actions = GoalActivities(engine)
            if start:
                await actions.load_plan(goal)
                for name in ("inspect", "verify"):
                    await actions.run_task(TaskRequest(goal, 1, name))
            snapshot = await actions.refresh_goal(goal)
            assert all(t.verified for t in snapshot.tasks)
        finally:
            await engine.dispose()

    asyncio.run(historical(start=True))
    history = """
        SELECT id,goal_id,task_id,logical_work_id,evidence_digest,verified,valid_until
        FROM tasks.task_results ORDER BY id
    """
    with connect(d.admin) as db:
        assert db.execute("SELECT to_regclass('tasks.runtime_specs')").fetchone() == (None,)
        before = db.execute(history).fetchall()
        assert len(before) == 2
    request.getfixturevalue("runtime_database")
    command.upgrade(Config(str(ROOT / "alembic.ini")), "0007_runtime_evidence")
    asyncio.run(historical(start=False))
    with connect(d.admin) as db:
        assert db.execute(history).fetchall() == before
        assert db.execute("SELECT 1 FROM tasks.runtime_specs").fetchall() == []
        assert db.execute("SELECT 1 FROM tasks.runtime_evidence").fetchall() == []
