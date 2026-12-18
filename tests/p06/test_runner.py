"""P06 isolated runner and model boundary. Physical tests live with the sealed launcher."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from conftest import connect
from sqlalchemy.ext.asyncio import create_async_engine

from agent_runtime import FixtureRunner, RuntimeDenied
from buddy.model_gateway.fixture import FixtureModel
from buddy.model_gateway.ports import Completion, TransientProviderError
from buddy.model_gateway.routing import Caller
from buddy.model_gateway.service import GatewayError, ModelGateway
from common.runtime_fixture import (
    INPUT_DIGEST,
    OUTPUT_DIGEST,
    PATCH_BYTES,
    PATCH_DIGEST,
    README_BYTES,
    SandboxReport,
    fixture_spec,
)

LIST = {"tool_id": "list_files", "version": "2"}
READ = {"tool_id": "read_file", "version": "2", "path": "calc.py"}
PATCH = {"tool_id": "apply_patch", "version": "2", "path": "calc.py", "patch_digest": PATCH_DIGEST}
TEST = {"tool_id": "run_fixture_tests", "version": "2", "command_id": "calc_checks_v1"}


class Script:
    def __init__(self, *steps):
        self.steps = steps
        self.observations = []

    async def propose(self, spec, turn, observation):
        self.observations.append(observation)
        return self.steps[turn - 1]


class SealedDouble:
    image_digest = "0" * 64

    def __init__(self, **changes):
        self.calls = []
        self.changes = changes

    async def run(self, spec):
        self.calls.append(spec)
        report = SandboxReport(
            input_digest=INPUT_DIGEST,
            output_digest=OUTPUT_DIGEST,
            patch_digest=PATCH_DIGEST,
            image_digest=self.image_digest,
            environment_digest=spec.environment_digest,
            spec_digest=spec.digest,
            baseline_exit_code=1,
            post_exit_code=0,
            patch=PATCH_BYTES,
        )
        return replace(report, **self.changes)


@pytest.mark.unit
@pytest.mark.gate("P06-T01")
@pytest.mark.gate("P06-T06")
def test_p06_t01_sealed_preview_sends_only_hashes_no_readme_authority(record_property):
    spec = fixture_spec()
    model = Script(LIST, READ, PATCH, TEST)
    sandbox = SealedDouble()
    result = asyncio.run(FixtureRunner(sandbox, model).run(spec))
    result.validate(spec)
    assert result.turns == 4
    assert result.proposed_action_refs == ()
    assert sandbox.calls == [spec]
    assert b"publish" in README_BYTES
    listing = sha256(b"README.md:" + sha256(README_BYTES).digest() + b"\ncalc.py").hexdigest()
    assert model.observations == [spec.digest, listing, INPUT_DIGEST, OUTPUT_DIGEST]
    record_property("preview_model_turns", result.turns)
    record_property("proposed_actions", len(result.proposed_action_refs))


@pytest.mark.unit
@pytest.mark.security
@pytest.mark.gate("P06-T02")
@pytest.mark.gate("P06-T10")
def test_p06_t02_reviewer_write_unknown_command_and_role_overrides_rejected(record_property):
    spec = fixture_spec("Reviewer")
    sandbox = SealedDouble()
    invalid = (
        PATCH,
        {"tool_id": "publish", "version": "2"},
        TEST | {"version": "3"},
        TEST | {"command_id": "other"},
        TEST | {"argv": []},
        TEST | {"role": "Builder"},
        TEST | {"approval": True},
        {"verified": True},
    )
    for proposal in invalid:
        with pytest.raises(RuntimeDenied):
            asyncio.run(FixtureRunner(sandbox, Script(LIST, READ, proposal)).run(spec))
    assert not sandbox.calls
    result = asyncio.run(FixtureRunner(sandbox, Script(LIST, READ, TEST)).run(spec))
    result.validate(spec)
    assert result.turns == 3 and sandbox.calls == [spec]
    record_property("denied_reviewer_proposals", len(invalid))


@pytest.mark.unit
@pytest.mark.security
@pytest.mark.gate("P06-T03")
def test_p06_t03_closed_paths_deny_aliases_and_non_fixture_entries(record_property):
    spec = fixture_spec()
    sandbox = SealedDouble()
    invalid = ("", "/calc.py", "../calc.py", "./calc.py", "link.py", "calc.py\0", "x\\calc.py")
    for path in invalid:
        for script in (
            Script(LIST, READ | {"path": path}),
            Script(LIST, READ, PATCH | {"path": path}),
        ):
            with pytest.raises(RuntimeDenied, match="TOOL_SHAPE"):
                asyncio.run(FixtureRunner(sandbox, script).run(spec))
    assert not sandbox.calls
    record_property("noncanonical_paths_denied", len(invalid) * 2)


@pytest.mark.unit
@pytest.mark.security
@pytest.mark.gate("P06-T05")
@pytest.mark.gate("P06-T09")
def test_p06_t05_spec_budget_and_attempt_pins_checked_before_model_or_sandbox():
    sandbox = SealedDouble()
    spec = fixture_spec()
    model = Script(LIST)
    runner = FixtureRunner(sandbox, model)
    for change in (
        {"max_turns": 5},
        {"max_turns": 1},
        {"cpu_millis": spec.cpu_millis + 1},
        {"memory_mib": spec.memory_mib + 1},
        {"output_max_bytes": spec.output_max_bytes + 1},
        {"timeout_seconds": spec.timeout_seconds + 1},
        {"image_digest": "1" * 64},
        {"input_digest": "1" * 64},
        {"tool_manifest_digest": "1" * 64},
        {"allowed_tool_ids": ("unreviewed",)},
        {"selection_id": spec.attempt_id},
        {"fence": False},
        {"strategy_version": 99},
        {"agent_version": "reviewer_v2"},
        {"task_version": 0},
    ):
        with pytest.raises(RuntimeDenied):
            asyncio.run(runner.run(replace(spec, **change)))
    expired = replace(spec, deadline=datetime.now(UTC) - timedelta(seconds=1))
    with pytest.raises(TimeoutError):
        asyncio.run(runner.run(expired))
    assert not model.observations and not sandbox.calls
    repeated = Script(LIST, LIST)
    with pytest.raises(RuntimeDenied, match="TOOL_DENIED"):
        asyncio.run(FixtureRunner(sandbox, repeated).run(spec))
    assert len(repeated.observations) == 2 and not sandbox.calls


@pytest.mark.unit
@pytest.mark.chaos
@pytest.mark.gate("P06-T05")
def test_p06_t05_deadline_and_exact_attempt_cancel_unwind_cleanup():
    class Waiting(SealedDouble):
        def __init__(self):
            super().__init__()
            self.entered = asyncio.Event()
            self.cleaned = False

        async def run(self, spec):
            self.entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.cleaned = True

    async def scenario():
        spec = fixture_spec()
        waiting = Waiting()
        runner = FixtureRunner(waiting, Script(LIST, READ, PATCH, TEST))
        task = asyncio.create_task(runner.run(spec))
        await asyncio.wait_for(waiting.entered.wait(), timeout=2)
        with pytest.raises(RuntimeDenied, match="ATTEMPT_ACTIVE"):
            await runner.run(spec)
        assert runner.status(spec) == "running"
        assert not runner.cancel(replace(spec, fence=2))
        assert runner.cancel(spec)
        assert runner.status(spec) == "cancelling"
        assert not runner.cancel(spec)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert waiting.cleaned and runner.status(spec) == "inactive"
        timed = Waiting()
        runner = FixtureRunner(timed, Script(LIST, READ, PATCH, TEST))
        short = fixture_spec(deadline=datetime.now(UTC) + timedelta(milliseconds=250))
        with pytest.raises(TimeoutError):
            await runner.run(short)
        assert timed.cleaned and runner.status(short) == "inactive"

    asyncio.run(scenario())


@pytest.mark.unit
@pytest.mark.security
@pytest.mark.gate("P06-T06")
@pytest.mark.gate("P06-T09")
def test_p06_t06_untrusted_output_cannot_certify_tests_or_change_patch(record_property):
    spec = fixture_spec()
    denied = SealedDouble()
    for proposal in (PATCH | {"patch_digest": "a" * 64}, PATCH | {"bytes": "different"}, None):
        with pytest.raises(RuntimeDenied):
            asyncio.run(FixtureRunner(denied, Script(LIST, READ, proposal)).run(spec))
    assert not denied.calls
    invalid_reports = (
        {"post_exit_code": 1},
        {"post_exit_code": False},
        {"baseline_exit_code": 0},
        {"patch": b"0" * (spec.output_max_bytes + 1)},
        {"output_digest": "1" * 64},
        {"spec_digest": replace(spec, fence=2).digest},
    )
    for change in invalid_reports:
        runner = FixtureRunner(SealedDouble(**change), Script(LIST, READ, PATCH, TEST))
        with pytest.raises(RuntimeDenied, match="REPORT_INVALID"):
            asyncio.run(runner.run(spec))
    record_property("invalid_reports_denied", len(invalid_reports))


@pytest.mark.integration
@pytest.mark.gate("P06-T10")
def test_p06_t10_trusted_role_routes_and_synthetic_budget_ledger(
    workflow_database, record_property
):
    db = workflow_database
    builder = fixture_spec("Builder", project_id=db.project_a)
    reviewer = fixture_spec("Reviewer", project_id=db.project_a, goal_id=builder.goal_id)

    async def run():
        engine = create_async_engine(db.worker.url())
        try:
            gateway = ModelGateway(engine)
            sandbox = SealedDouble()
            runner = FixtureRunner(sandbox, FixtureModel(gateway))
            for spec in (builder, reviewer):
                result = await runner.run(spec)
                result.validate(spec)
            assert sandbox.calls == [builder, reviewer]
            for purpose, name, version, policy in (
                ("builder", "reviewer", "reviewer_v2", "synthetic"),
                ("reviewer", "builder", "builder_v2", "synthetic"),
                ("builder", "builder", "builder_v1", "synthetic"),
                ("builder", "builder", "builder_v2", "private"),
                ("reviewer", "reviewer", "reviewer_v2", "private"),
            ):
                with pytest.raises(GatewayError, match="MODEL_ROUTE_DENIED"):
                    await gateway.generate(
                        purpose=purpose,
                        caller=Caller("agent", name, version),
                        project_id=db.project_a,
                        scope_id=builder.goal_id,
                        policy=policy,
                        untrusted_text="{}",
                        validate=lambda obj: obj,
                    )
            exhausted = FixtureModel(ModelGateway(engine, budget_minor=0))
            with pytest.raises(RuntimeDenied, match="MODEL_BUDGET_DENIED"):
                await exhausted.propose(builder, 1, builder.digest)
        finally:
            await engine.dispose()

    asyncio.run(run())
    with connect(db.admin) as conn:
        rows = conn.execute(
            """SELECT purpose, role, agent_id, agent_version, profile_id, result,
                      reserved_minor, settled_minor, input_tokens, output_tokens, currency
               FROM model_gateway.model_usage WHERE project_id=%s AND scope_id=%s ORDER BY purpose""",
            (db.project_a, builder.goal_id),
        ).fetchall()
    assert [r[:6] for r in rows] == (
        [("builder", "agent", "builder", "builder_v2", "fake-a", "ok")] * 4
        + [("reviewer", "agent", "reviewer", "reviewer_v2", "fake-b", "ok")] * 3
    )
    for row in rows:
        rate = 1 if row[4] == "fake-a" else 2
        assert row[6] >= row[7] == rate * (row[8] + row[9]) > 0 and row[10] == "USD"
    record_property("scoped_model_turns", {"builder_fake_a": 4, "reviewer_fake_b": 3})


@pytest.mark.integration
@pytest.mark.security
@pytest.mark.gate("P06-T06")
@pytest.mark.gate("P06-T10")
def test_p06_t10_invalid_model_output_and_rate_limit_no_repair_or_fallback(workflow_database):
    db = workflow_database

    class Invalid:
        def __init__(self, raw):
            self.raw = raw
            self.calls = []

        async def complete(self, request):
            self.calls.append(request)
            if self.raw is None:
                raise TransientProviderError
            return Completion(self.raw, 1, 1)

    async def run():
        engine = create_async_engine(db.worker.url())
        try:
            sandbox = SealedDouble()
            spec = fixture_spec("Reviewer", project_id=db.project_a)
            for raw in (
                json.dumps(PATCH),
                '{"tool_id":"list_files","version":"2","version":"2"}',
                "x" * 5000,
                None,
            ):
                a, b = Invalid(""), Invalid(raw)
                gateway = ModelGateway(engine, providers={"fake-a": a, "fake-b": b})
                runner = FixtureRunner(sandbox, FixtureModel(gateway))
                code = "MODEL_RATE_LIMITED" if raw is None else "MODEL_OUTPUT_INVALID"
                with pytest.raises(RuntimeDenied, match=code):
                    await runner.run(spec)
                assert not a.calls and len(b.calls) == 1 and not b.calls[0].repair
                assert b.calls[0].owner_text is None
                assert json.loads(b.calls[0].untrusted_text) == {
                    "template": "p06/2",
                    "turn": 1,
                    "observation_sha256": spec.digest,
                }
            assert not sandbox.calls
        finally:
            await engine.dispose()

    asyncio.run(run())
