"""Immutable synthetic publication actions. Use parse_action on original wire bytes before any JSON coercion.

Restricted RFC 8785 equivalent, NOT a general JCS encoder. All keys are fixed ASCII.
All strings are ASCII references, Git refs, lowercase hex or limited ASCII text; none can
contain escapes, controls or surrogate code points. Thus UTF-16 ordering equals Python
key ordering. Only the integers 1..3 occur and their shortest decimal encodings are
identical in ECMAScript and Python. No floats, bools, nulls, arrays or extension fields.
The pinned CPython json encoder emits compact UTF-8; tests/security/test_policy.py pins
independent ECMAScript vectors. Revisit this proof before admitting new payload types.
"""

import json
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from common.strict_json import decode_json

type Ref = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")]
type Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type GitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
type GitBranch = Annotated[str, Field(pattern=r"^buddy/[0-9a-f]{32}/r[1-3]$")]
type GithubOperation = Literal["github.publish_branch", "github.create_pull_request"]
type Revision = Annotated[int, Field(ge=1, le=3)]


class FrozenModel(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        frozen=True,
        revalidate_instances="always",
        hide_input_in_errors=True,
    )


class FakePublish(FrozenModel):
    operation: Literal["fake_publish"]
    target_id: Ref
    artifact_sha256: Digest


class _GitPayload(FrozenModel):
    installation_id: Ref
    repository_id: Ref
    base_sha: GitSha


class PublishBranch(_GitPayload):
    operation: Literal["github.publish_branch"]
    commit_sha: GitSha
    branch: GitBranch
    artifact_sha256: Digest

    @property
    def target_id(self) -> str:
        # Lock physical resources, not a particular action, installation, or commit.
        return "ghb:" + sha256(f"{self.repository_id}/{self.branch}".encode()).hexdigest()


class CreatePullRequest(_GitPayload):
    operation: Literal["github.create_pull_request"]
    head_branch: GitBranch
    head_sha: GitSha
    base_branch: Literal["main"]
    title: Annotated[str, Field(pattern=r"^[A-Za-z0-9 :;._-]{1,200}$")]
    body: Annotated[str, Field(pattern=r"^[A-Za-z0-9 :;._-]{0,512}$")]

    @property
    def target_id(self) -> str:
        pair = f"{self.repository_id}/{self.head_branch}/{self.base_branch}"
        return "ghp:" + sha256(pair.encode()).hexdigest()


class Binding(FrozenModel):
    action_id: Ref
    goal_id: Ref
    task_id: Ref
    project_id: Ref
    plan_revision: Revision
    actor_scope_id: Ref


class Action(Binding):
    # Strict integer, not Literal[2]: equality alone would also admit 2.0.
    schema_version: Annotated[int, Field(ge=2, le=2)]
    payload: Annotated[
        FakePublish | PublishBranch | CreatePullRequest, Field(discriminator="operation")
    ]


def parse_action(raw: object) -> Action:
    """Only trusted constructors may submit already decoded values; bound raw wire input."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if isinstance(raw, bytes):
        if len(raw) > 8192:
            raise ValueError("action too large")
        try:
            raw = decode_json(raw)
        except (ValueError, RecursionError):
            raise ValueError("invalid action JSON") from None
    return Action.model_validate(raw)


def canonical_bytes(action: Action) -> bytes:
    """Revalidate even frozen models: model_copy(update=...) bypasses field validation."""
    validated = parse_action(action)
    return json.dumps(
        validated.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def action_hash(action: Action) -> str:
    """Identity of the complete action, not authorization to dispatch it."""
    return sha256(canonical_bytes(action)).hexdigest()


def expected_receipt(action: Action) -> str:
    """Identity marker, not proof of effect. Check against the scoped, fenced SQL receipt."""
    action = parse_action(action)
    provider = "fake_publish" if isinstance(action.payload, FakePublish) else "github"
    marker = f"{provider}:v1\0{action.action_id}\0{action.payload.target_id}\0{action_hash(action)}"
    return sha256(marker.encode()).hexdigest()
