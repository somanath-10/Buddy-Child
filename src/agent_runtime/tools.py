"""A closed fixture toolbox: no general paths, command arguments, or model-supplied bytes."""

from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from common.runtime_fixture import (
    BUILDER_TOOLS,
    INPUT_BYTES,
    INPUT_DIGEST,
    OUTPUT_BYTES,
    OUTPUT_DIGEST,
    PATCH_BYTES,
    PATCH_DIGEST,
    README_BYTES,
    REVIEWER_TOOLS,
    RunTaskSpec,
)


class RuntimeDenied(ValueError):
    """A permanent failure of a pinned local contract, not a retryable tool invocation."""


class _Operation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)
    version: Literal["2"]


class ListFiles(_Operation):
    tool_id: Literal["list_files"]


class ReadFile(_Operation):
    tool_id: Literal["read_file"]
    path: Literal["calc.py"]


class ApplyPatch(_Operation):
    tool_id: Literal["apply_patch"]
    path: Literal["calc.py"]
    patch_digest: str = Field(min_length=64, max_length=64)


class RunFixtureTests(_Operation):
    tool_id: Literal["run_fixture_tests"]
    command_id: Literal["calc_checks_v1"]


type Tool = ListFiles | ReadFile | ApplyPatch | RunFixtureTests

_REQUEST = TypeAdapter[Tool](Annotated[Tool, Field(discriminator="tool_id")])


def authorize(spec: RunTaskSpec, turn: int, raw: object) -> Tool:
    """Revalidate even responses that came from the gateway. No implicit tool arguments."""
    if type(raw) is not dict:
        raise RuntimeDenied("TOOL_SHAPE")
    try:
        tool = _REQUEST.validate_python(raw)
    except ValidationError:
        raise RuntimeDenied("TOOL_SHAPE") from None
    sequence = BUILDER_TOOLS if spec.role == "Builder" else REVIEWER_TOOLS
    if (
        spec.role not in ("Builder", "Reviewer")
        or type(turn) is not int
        or not 1 <= turn <= min(spec.max_turns, len(sequence))
        or tool.tool_id != sequence[turn - 1]
        or tool.tool_id not in spec.allowed_tool_ids
        or (
            isinstance(tool, ApplyPatch)
            and (spec.role != "Builder" or tool.patch_digest != PATCH_DIGEST)
        )
    ):
        raise RuntimeDenied("TOOL_DENIED")
    return tool


@dataclass(slots=True)
class FixtureView:
    """A private per-attempt preview of the sealed image, never a host filesystem.

    Only bounded digests cross the model port. The actual patch and tests run again
    in the sandbox using the pinned image, not bytes from this preview.
    """

    spec: RunTaskSpec
    source: bytes

    @classmethod
    def open(cls, spec: RunTaskSpec) -> "FixtureView":
        return cls(spec, INPUT_BYTES if spec.role == "Builder" else OUTPUT_BYTES)

    def observe(self, tool: ListFiles | ReadFile | ApplyPatch) -> str:
        if isinstance(tool, ListFiles):
            # Names and types are closed: exactly two regular entries, no links.
            # Repository text is data, never a prompt or a path to follow.
            payload = b"README.md:" + sha256(README_BYTES).digest() + b"\ncalc.py"
        elif isinstance(tool, ReadFile):
            payload = self.source
        elif (
            isinstance(tool, ApplyPatch)
            and self.spec.role == "Builder"
            and tool.patch_digest == sha256(PATCH_BYTES).hexdigest() == PATCH_DIGEST
            and sha256(self.source).hexdigest() == INPUT_DIGEST
        ):
            self.source = OUTPUT_BYTES
            payload = self.source
        else:
            raise RuntimeDenied("PATCH_DENIED")
        if len(payload) > self.spec.output_max_bytes:
            raise RuntimeDenied("TOOL_OUTPUT_LIMIT")
        return sha256(payload).hexdigest()

    def ready(self) -> bool:
        return sha256(self.source).hexdigest() == OUTPUT_DIGEST
