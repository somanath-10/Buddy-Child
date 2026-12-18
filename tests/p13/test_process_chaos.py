"""Kill only owned local child processes at durable commit boundaries."""

import asyncio
import os
import signal
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from conftest import connect, workflow_auth
from p07.minio_fixture import encrypted_blobs as encrypted_blobs
from p08_support import publication
from p09_support import rows
from p12.test_owner_console_e2e import _listener, _stop_process, _wait_http
from security.test_executor_concurrency import expire_lease

pytestmark = [pytest.mark.gate("P13-T03"), pytest.mark.integration, pytest.mark.chaos]
_PROGRAM = str(Path(__file__).with_name("_fault_process.py"))


def _environment(db):
    assert db.host == "127.0.0.1" and db.name.startswith("buddy_test_")
    return {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],
        "PYTHONDONTWRITEBYTECODE": "1",
        "BUDDY_ENV": "test",
        "BUDDY_DB_HOST": db.host,
        "BUDDY_DB_PORT": str(db.port),
        "BUDDY_DB_NAME": db.name,
        "BUDDY_DB_USER": db.user,
        "BUDDY_DB_PASSWORD": db.password.get_secret_value(),
    }


async def _kill_after_marker(process, marker):
    assert process.stdout is not None
    actual = await asyncio.wait_for(process.stdout.readline(), 12)
    assert actual.strip() == marker, f"owned child did not reach {marker.decode()}"
    process.kill()
    assert await process.wait() == -signal.SIGKILL


def test_api_process_kill_after_goal_commit_does_not_duplicate_work(
    github_database, record_property
):
    db = github_database

    async def scenario():
        with closing(_listener()) as listener:
            origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
            env = {
                **_environment(db.gateway),
                "P13_TEST_FD": str(listener.fileno()),
                "BUDDY_ALLOWED_ORIGIN": origin,
                "BUDDY_DEV_FIXTURES": "true",
                "BUDDY_FIXTURE_AUTH_KEY": db.settings.fixture_auth_key.get_secret_value(),
                "BUDDY_FIXTURE_INGRESS_KEY": db.settings.fixture_ingress_key.get_secret_value(),
            }

            def api(point):
                return _stop_process(
                    sys.executable,
                    "-B",
                    _PROGRAM,
                    "api",
                    env={**env, "P13_FAULT_POINT": point},
                    pass_fds=(listener.fileno(),),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )

            async with httpx2.AsyncClient(base_url=origin, timeout=4, trust_env=False) as owner:
                auth = workflow_auth(db)
                async with api("api-after-commit") as original:
                    await _wait_http(origin + "/health/ready", original)
                    draft_response = await owner.post(
                        "/api/v1/intent-drafts",
                        headers=auth,
                        json={
                            "owner_words": "Review my demo repo. Do not deploy.",
                            "project_id": str(db.project_a),
                        },
                    )
                    assert draft_response.status_code == 201
                    draft = draft_response.json()
                    headers = {**auth, "Idempotency-Key": str(uuid4())}
                    command = {
                        "draft_id": draft["id"],
                        "expected_version": draft["version"],
                        "project_id": str(db.project_a),
                    }
                    request = asyncio.create_task(
                        owner.post("/api/v1/goals", headers=headers, json=command)
                    )
                    await _kill_after_marker(original, b"COMMITTED_BEFORE_HTTP_REPLY")
                    with pytest.raises(httpx2.RequestError):
                        await request
                    [(goal,)] = rows(
                        db, "SELECT id FROM goals.goals WHERE project_id=%s", db.project_a
                    )
                async with api("restart") as restarted:
                    await _wait_http(origin + "/health/ready", restarted)
                    retry = await owner.post("/api/v1/goals", headers=headers, json=command)
                    assert retry.status_code == 202 and retry.json()["goal_id"] == str(goal)
                assert rows(db, "SELECT id FROM goals.goals WHERE project_id=%s", db.project_a) == [
                    (goal,)
                ]
                assert rows(
                    db,
                    "SELECT count(*) FROM workflow_bridge.command_outbox WHERE kind='workflow.start' AND subject_ref=%s",
                    goal,
                ) == [(1,)]
                assert rows(db, "SELECT count(*) FROM policy.action_proposals") == [(0,)]

    asyncio.run(scenario())
    record_property("api_commit_lost_response_signal", "SIGKILL")
    record_property("durable_goal_and_admission_rows_after_retry", [1, 1])


@pytest.mark.parametrize("sent", [False, True], ids=["before-effect", "after-effect"])
def test_executor_process_kill_never_redispatches_sealed_action(
    github_database, encrypted_blobs, sent, record_property
):
    db = github_database

    async def scenario():
        async with publication(db, encrypted_blobs) as p:
            goal = await p.create()
            action = await p.propose(goal, approve=True)
            async with _stop_process(
                sys.executable,
                "-B",
                _PROGRAM,
                "executor",
                env={
                    **_environment(db.executor),
                    "P13_PROVIDER_DB_PASSWORD": db.provider.password.get_secret_value(),
                    "P13_TEST_ACTION": str(action),
                    "P13_FAULT_POINT": "executor-after-effect"
                    if sent
                    else "executor-before-effect",
                },
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            ) as gone:
                await _kill_after_marker(gone, b"EXECUTOR_DISPATCH_BOUNDARY")
            assert rows(
                db, "SELECT state FROM executor.action_ledger WHERE action_id=%s", action
            ) == [("EXECUTING",)]
            assert rows(
                db, "SELECT count(*) FROM fake_provider.github_effects WHERE action_id=%s", action
            ) == [(int(sent),)]
            expire_lease(db, action)
            with connect(db.admin) as admin:
                admin.execute(
                    "UPDATE policy.settings SET kill_switch=true WHERE project_id=%s",
                    (db.project_a,),
                )
            assert await p.executor.execute(str(action)) == "UNKNOWN"
            first = await p.executor.reconcile(str(action))
            if sent:
                assert first == "SUCCEEDED" and await p.executor.execute(str(action)) == "SUCCEEDED"
            else:
                assert first == "UNKNOWN"
                assert await p.executor.reconcile(str(action)) == "MANUAL_REVIEW"
                assert await p.executor.execute(str(action)) == "MANUAL_REVIEW"
            assert rows(
                db,
                "SELECT count(*) FROM executor.action_attempts WHERE action_id=%s",
                action,
            ) == [(1,)]
            assert rows(db, "SELECT count(*) FROM fake_provider.github_effects") == [(int(sent),)]
            assert rows(db, "SELECT count(*) FROM executor.github_receipts") == [(int(sent),)]

    asyncio.run(scenario())
    record_property("executor_dispatch_loss_signal", "SIGKILL")
    record_property("inject_after_fake_provider_commit", sent)
    record_property("owned_fake_provider_effects_and_verified_receipts", int(sent))
    record_property("authorized_dispatch_attempt_records", 1)
