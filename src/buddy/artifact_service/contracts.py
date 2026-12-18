"""Owner-facing projections omit every storage handle and all object/key material."""

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from re import fullmatch
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from common.actor import ProjectScope
from common.runtime_fixture import PATCH_BYTES
from integrations.object_store import EncryptionEvidence

MAX_BYTES = 1_048_576
type OutputType = Literal["text/x-diff", "application/json"]
type MediaType = OutputType | Literal["application/octet-stream"]


class ArtifactDenied(ValueError):
    def __init__(self) -> None:
        super().__init__("ARTIFACT_DENIED")


class ArtifactUnavailable(ArtifactDenied):
    """Opaque dependency/integrity failure; never expose provider errors or bytes."""


@dataclass(frozen=True, slots=True)
class ArtifactChain:
    goal_id: UUID
    revision: int
    task_id: str
    attempt_id: UUID
    outcome_id: UUID
    action_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class StagedArtifact:
    """Ephemeral proof of read-back, not a runner DTO or a durable credential."""

    artifact_id: UUID
    scope: ProjectScope
    media_type: MediaType
    byte_size: int
    evidence: EncryptionEvidence
    _seal: object = field(repr=False)


class ArtifactLink(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    schema_version: Literal[2] = 2
    artifact_id: UUID
    project_id: UUID
    sha256: str
    link_type: Literal["goal", "task", "attempt", "action", "outcome"]
    subject_id: str
    role: Literal["input", "diff", "evidence", "receipt"]


class CatalogSource(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    kind: Literal["package", "tool"]
    catalog_id: str
    namespace: str
    name: str
    version: str


class ArtifactView(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    artifact_id: UUID
    project_id: UUID
    sha256: str
    size_bytes: int
    content_type: MediaType
    encryption_mode: Literal["fixture_simulated", "managed_key"]
    retained_until: datetime
    revision: int | None
    links: list[ArtifactLink]
    catalog: CatalogSource | None


def check_content(content: bytes, expected_sha256: str) -> None:
    if (
        type(content) is not bytes
        or not 0 < len(content) <= MAX_BYTES
        or type(expected_sha256) is not str
        or sha256(content).hexdigest() != expected_sha256
    ):
        raise ArtifactDenied()


def check_attestation(proof: EncryptionEvidence, mode: str, digest: str) -> None:
    if (
        type(proof) is not EncryptionEvidence
        or proof.mode not in ("managed_key", "fixture_simulated")
        or proof.mode != mode
        or proof.sha256 != digest
        or not isinstance(proof.key_ref, str)
        or not fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", proof.key_ref)
    ):
        raise ArtifactUnavailable()


def check_output(content: bytes, media_type: OutputType) -> None:
    if media_type == "text/x-diff" and content == PATCH_BYTES:
        return
    if media_type == "application/json" and len(content) <= 16_384:
        return  # Canonical bytes are re-derived from the current plan before upload.
    raise ArtifactDenied()
