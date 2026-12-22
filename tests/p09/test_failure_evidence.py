"""Only a sealed, separately launched failing check may become a learner failure."""

import asyncio
import json
import runpy
from dataclasses import replace
from hashlib import sha256
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from security.test_runtime_reports import ReplayDouble, independent, report
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.testing import ActivityEnvironment

from agent_runtime import FixtureRunner
from buddy.goals.workflow import locked_goal
from buddy.module_events.postgres import claim_one, finish_claim
from buddy.verification.failures import confirmed_failure
from buddy.verification.runtime import FailedReceipt, VerificationFailed, verify_independently
from buddy.workflows.activities import GoalActivities
from buddy.workflows.contracts import WORKFLOW_NAME, FinishRequest, TaskRequest
from buddy.workflows.runtime import RuntimeDispatch
from common.runtime_fixture import (
    INPUT_DIGEST,
    OUTPUT_DIGEST,
    PATCH_BYTES,
    PATCH_DIGEST,
    RunResult,
    fixture_spec,
)
from fixture_launcher import DockerSandbox, SandboxError
from fixture_launcher import docker as launcher_module
from fixture_launcher.docker import _report

pytestmark = [pytest.mark.integration, pytest.mark.gate("P09-T02")]
WRONG = b"synthetic wrong change"


def failing(spec, **changes):
    return replace(
        report(spec),
        **{
            "post_exit_code": 1,
            "patch": WRONG,
            "patch_digest": sha256(WRONG).hexdigest(),
            "output_digest": "a" * 64,
            **changes,
        },
    )


class FailingSandbox(ReplayDouble):
    def __init__(self, **changes):
        self.changes = changes

    async def run(self, spec):
        return failing(spec, **self.changes)

    async def reap(self, spec=None):
        return 0


class Runner:
    """An untrusted runner that claims success."""

    async def run(self, spec):
        return RunResult(spec, report(spec), spec.max_turns)


@pytest.fixture
def database(runtime_database):
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    return runtime_database


def drive(db, sandbox, runner=None):
    from conftest import create_runtime_goal

    goal = str(create_runtime_goal(db))

    async def scenario():
        engine = create_async_engine(db.worker.url(), hide_parameters=True)
        bridge = create_async_engine(db.relay.url(), hide_parameters=True)
        try:
            env = ActivityEnvironment()
            run = str(uuid4())
            start = await claim_one(bridge)
            assert await finish_claim(bridge, start, run_id=run)
            env.info = replace(
                env.info,
                workflow_type=WORKFLOW_NAME,
                workflow_id=f"goal:{goal}",
                workflow_run_id=run,
            )
            actions = GoalActivities(engine, runtime=RuntimeDispatch(runner or Runner(), sandbox))
            plan = await env.run(actions.load_plan, goal)
            with pytest.raises(Exception, match="INVALID_EVIDENCE"):
                await env.run(actions.run_task, TaskRequest(goal, plan.revision, "patch"))
            return await env.run(actions.finish_goal, FinishRequest(goal, plan.revision, "FAILED"))
        finally:
            await bridge.dispose()
            await engine.dispose()

    assert asyncio.run(scenario()) == "FAILED"
    return UUID(goal)


def test_confirmed_failure_is_saved_and_labelled_once(database):
    drive(database, FailingSandbox())
    with connect(database.admin) as admin:
        evidence, digest = admin.execute(
            "SELECT attempt_id,evidence_digest FROM verification.failure_evidence"
        ).fetchone()
        assert admin.execute(
            """
            SELECT label,learning_eligible,test_passed,criteria_passed,security_passed,
                result_id,evidence_digest,final_attempt_id FROM verification.verified_outcomes
            WHERE label<>'excluded'
            """
        ).fetchall() == [("failure", True, False, None, None, None, digest, evidence)]
        assert admin.execute("SELECT count(*) FROM tasks.task_results").fetchone() == (0,)
        assert admin.execute(
            "SELECT count(*) FROM tasks.task_attempts WHERE status='FAILED'"
        ).fetchone() == (1,)


@pytest.mark.parametrize(
    "changes",
    [
        {"post_exit_code": 2},
        {"baseline_exit_code": 0},
        {"image_digest": "f" * 64},
        {"spec_digest": "f" * 64},
        {"patch_digest": "f" * 64},
    ],
)
def test_anything_else_is_an_excluded_diagnostic(database, changes):
    drive(database, FailingSandbox(**changes))
    with connect(database.admin) as admin:
        assert admin.execute("SELECT count(*) FROM verification.failure_evidence").fetchone() == (
            0,
        )
        assert admin.execute(
            "SELECT DISTINCT label FROM verification.verified_outcomes"
        ).fetchall() == [("excluded",)]


def test_unsealed_receipts_and_direct_labels_are_refused(database):
    goal = drive(database, FailingSandbox(post_exit_code=2))
    with connect(database.admin) as admin:
        attempt, spec_digest = admin.execute(
            "SELECT attempt_id,spec_digest FROM tasks.runtime_specs"
        ).fetchone()
        # The attempt has ended, so no later evidence may be attached to it.
        with pytest.raises(psycopg.errors.CheckViolation, match="FAILURE_LINEAGE_REQUIRED"):
            admin.execute(
                """
                INSERT INTO verification.failure_evidence(attempt_id,goal_id,spec_digest,
                    input_digest,output_digest,patch_digest,image_digest,environment_digest,
                    baseline_exit_code,post_exit_code,evidence_digest)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1,1,%s)
                """,
                (attempt, goal, spec_digest, *("b" * 64 for _ in range(6))),
            )


def test_a_seal_is_bound_to_one_dispatch(database):
    from conftest import create_runtime_goal

    goal = str(create_runtime_goal(database))

    async def scenario():
        engine = create_async_engine(database.worker.url(), hide_parameters=True)
        try:
            await GoalActivities(
                engine, runtime=RuntimeDispatch(Runner(), FailingSandbox())
            ).load_plan(goal)
            async with locked_goal(engine, goal) as state:
                work = await state.execution(1)
                attempt, spec = await work.claim_runtime(
                    work.work["patch"], delivery=1, image_digest=ReplayDouble.image_digest
                )
            with pytest.raises(VerificationFailed) as caught:
                await verify_independently(
                    spec, RunResult(spec, report(spec), spec.max_turns), FailingSandbox()
                )
            receipt = caught.value.receipt
            good = await independent(spec)
            async with locked_goal(engine, goal) as state:
                for forged in (
                    FailedReceipt(receipt.check, object()),
                    replace(receipt, check=good.check),
                    replace(receipt, _seal=good._seal),
                ):
                    tx = await state.conn.begin_nested()
                    work = await state.execution(1)
                    await work.resolve(work.work["patch"], attempt, forged)
                    assert work.work["patch"].status == "FAILED"
                    assert (
                        await confirmed_failure(
                            state.conn, {"attempt_id": attempt.id}, work.draft, {}
                        )
                        is None
                    )
                    await tx.rollback()
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def container_output(**changes):
    return json.dumps(
        {
            "input": INPUT_DIGEST,
            "output": "a" * 64,
            "baseline": 1,
            "post": 1,
            "patch": WRONG.decode(),
            "role": "builder",
        }
        | changes
    ).encode()


class RecordedLauncher(DockerSandbox):
    """The real report parser over recorded container output; no engine is contacted."""

    def __init__(self, *outputs):
        super().__init__()
        self._digest = ReplayDouble.image_digest
        self.outputs = list(outputs)

    async def _execute(self, spec, check=None):
        return self.outputs.pop(0)

    async def reap(self, spec=None):
        return 0


class Script:
    async def propose(self, spec, turn, observation):
        tool = spec.allowed_tool_ids[turn - 1]
        extra = {
            "read_file": {"path": "calc.py"},
            "apply_patch": {"path": "calc.py", "patch_digest": PATCH_DIGEST},
            "run_fixture_tests": {"command_id": "calc_checks_v1"},
        }.get(tool, {})
        return {"tool_id": tool, "version": "2", **extra}


PASSED = {"output": OUTPUT_DIGEST, "post": 0, "patch": PATCH_BYTES.decode()}


def test_failing_container_output_reaches_the_learner_through_the_real_path(database):
    launcher = RecordedLauncher(container_output(), container_output())
    drive(database, launcher, FixtureRunner(launcher, Script()))
    assert not launcher.outputs  # the builder's launch and Verification's own
    with connect(database.admin) as admin:
        assert admin.execute(
            "SELECT count(*) FROM verification.verified_outcomes WHERE label='failure'"
        ).fetchone() == (1,)
        assert admin.execute("SELECT count(*) FROM tasks.task_results").fetchone() == (0,)


def test_a_claimed_failure_alone_is_never_a_sample(database):
    launcher = RecordedLauncher(container_output(), container_output(**PASSED))
    drive(database, launcher, FixtureRunner(launcher, Script()))
    assert not launcher.outputs
    with connect(database.admin) as admin:
        assert admin.execute("SELECT count(*) FROM verification.failure_evidence").fetchone() == (
            0,
        )
        assert admin.execute(
            "SELECT DISTINCT label FROM verification.verified_outcomes"
        ).fetchall() == [("excluded",)]


@pytest.mark.parametrize(
    "changes",
    [
        {"output": OUTPUT_DIGEST},  # the correct file failing means the checker broke
        {"patch": PATCH_BYTES.decode()},
        {"post": 2},
        {"post": True},
        {"baseline": 0},
        {"input": "f" * 64},
        {"output": "short"},
        {"output": 7},
        {"patch": "x" * 16385},
        {"role": "reviewer"},
        {"extra": 1},
    ],
)
def test_launcher_refuses_any_other_failing_output(changes):
    with pytest.raises(SandboxError, match="UNTRUSTED_OUTPUT"):
        _report(fixture_spec(), container_output(**changes))


def test_a_failing_report_never_passes_the_success_checks():
    spec = fixture_spec()
    failed = _report(spec, container_output())
    result = RunResult(spec, failed, spec.max_turns)
    result.validate_reported(spec)
    for strict in (
        lambda: failed.validate(spec),
        lambda: result.validate(spec),
        result.to_contract,
    ):
        with pytest.raises(ValueError, match="INVALID_EVIDENCE"):
            strict()
    with pytest.raises(ValueError, match="INVALID_RESULT"):
        replace(result, turns=1).validate_reported(spec)


@pytest.mark.parametrize("wrong", [False, True])
def test_fixed_wrong_change_runs_the_pinned_test_and_fails_it(tmp_path, monkeypatch, capsys, wrong):
    """The image's own entry point, without its container checks. Not a sandbox gate."""
    source = ROOT / "infrastructure" / "sandbox-images"
    module = runpy.run_path(str(source / "fixture.py"), run_name="fixture")
    base, work = tmp_path / "baseline", tmp_path / "work"
    base.mkdir()
    work.mkdir()
    for name, target in (("calc.py",) * 2, ("checks.py",) * 2, ("fixture-readme.txt", "README.md")):
        (base / target).write_bytes((source / name).read_bytes())
    scope = module["exercise"].__globals__
    monkeypatch.setitem(scope, "BASE", base)
    monkeypatch.setitem(scope, "WORK", work)
    module["exercise"]("builder", *([b"a * b"] if wrong else []))
    spec = fixture_spec()
    printed = _report(spec, capsys.readouterr().out.encode())
    assert printed.is_failure(spec) is wrong
    if not wrong:
        printed.validate(spec)


def test_only_host_composition_selects_the_wrong_change(monkeypatch):
    operations = []

    async def engine(*args, **kwargs):
        operations.append(args[-1])
        return b"a" * 64

    monkeypatch.setattr(launcher_module, "_engine", engine)
    for wrong, role in ((False, "Builder"), (True, "Builder"), (True, "Reviewer")):
        sandbox = DockerSandbox(wrong_change=wrong)
        sandbox._digest = "0" * 64
        spec = fixture_spec(role)
        asyncio.run(sandbox._create(spec, spec.deadline.timestamp()))
    assert operations == ["builder", "wrong-change", "reviewer"]
