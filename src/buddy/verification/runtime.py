"""Independent evidence for the one pinned, offline arithmetic fixture.

The runner's result is a proposal, not proof. Verification owns the second
launch and never sends model output, filenames or bytes to it.
"""

from dataclasses import dataclass
from hashlib import sha256

from buddy.plans.validation import canonical_json
from common.runtime_fixture import (
    INPUT_BYTES,
    OUTPUT_BYTES,
    PATCH_BYTES,
    RunResult,
    RunTaskSpec,
    SandboxPort,
    SandboxReport,
)


@dataclass(frozen=True, slots=True)
class VerifiedReceipt:
    result: RunResult
    check: SandboxReport
    _seal: object


# A process-local type boundary, not a credential or a network attestation.
# Neither a runner DTO nor a deserialized SQL record can be used as a new receipt.
_VERIFIED = object()


def _check(spec: RunTaskSpec, result: RunResult, check: SandboxReport) -> None:
    if type(result) is not RunResult or type(check) is not SandboxReport:
        raise ValueError("INVALID_RUNTIME_REPORT")
    result.validate(spec)
    check.validate(spec)
    # Compute independently from the approved fixture, not supplied digests.
    if (
        check is result.report
        or check != result.report
        or check.input_digest != sha256(INPUT_BYTES).hexdigest()
        or check.output_digest != sha256(OUTPUT_BYTES).hexdigest()
        or check.patch_digest != sha256(check.patch).hexdigest()
        or check.patch != PATCH_BYTES
        or (check.baseline_exit_code, check.post_exit_code) != (1, 0)
    ):
        raise ValueError("FIXTURE_VERIFICATION_FAILED")


async def verify_independently(
    spec: RunTaskSpec, result: RunResult, sandbox: SandboxPort
) -> VerifiedReceipt:
    if type(result) is not RunResult or sandbox.image_digest != spec.image_digest:
        raise ValueError("INVALID_RUNTIME_BINDING")
    result.validate(spec)
    check = await sandbox.run(spec)
    _check(spec, result, check)
    return VerifiedReceipt(result, check, (_VERIFIED, spec.digest))


def runtime_digest(spec: RunTaskSpec, draft_digest: str, dependencies: dict[str, str]) -> str:
    """Expected digest for reloading previously verified and persisted evidence."""
    binding = {
        "verification": "fixture_independent_replay_v1",
        "spec": spec.digest,
        "draft": draft_digest,
        "dependencies": dependencies,
        "baseline_exit_code": 1,
        "post_exit_code": 0,
        "patch": sha256(PATCH_BYTES).hexdigest(),
        "output": sha256(OUTPUT_BYTES).hexdigest(),
        "turns": spec.max_turns,
    }
    return sha256(canonical_json(binding).encode()).hexdigest()


def verify_runtime(
    output: object, spec: RunTaskSpec, draft_digest: str, dependencies: dict[str, str]
) -> str | None:
    if (
        type(output) is not VerifiedReceipt
        or output._seal != (_VERIFIED, spec.digest)
        or dependencies.keys() != ({"patch"} if spec.role == "Reviewer" else set())
    ):
        return None
    try:
        _check(spec, output.result, output.check)
    except ValueError:
        return None
    return runtime_digest(spec, draft_digest, dependencies)
