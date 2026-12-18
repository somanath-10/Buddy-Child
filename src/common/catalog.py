"""Narrow read port. Catalog entries are data, never executable capabilities."""

from collections.abc import Callable
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FIXTURE_MANIFEST_ID = "fixture_manifest_v1"
CatalogID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
ByteCount = Annotated[int, Field(ge=1, le=100_000_000)]


class CatalogDenied(ValueError):
    """No result or bytes may be used when the broker denies a request."""


class _Coordinate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
        revalidate_instances="always",
        hide_input_in_errors=True,
    )

    schema_version: Literal[2]
    kind: Literal["package", "tool"]
    catalog_id: CatalogID
    namespace: CatalogID
    name: CatalogID
    version: CatalogID

    @field_validator("schema_version", mode="before")
    @classmethod
    def strict_version(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("invalid catalog schema version")
        return value


class CatalogReadRequest(_Coordinate):
    project_id: CatalogID
    operation: Literal["metadata", "get_artifact"]
    expected_sha256: Digest | None
    max_bytes: ByteCount

    @model_validator(mode="after")
    def require_digest(self) -> Self:
        if self.operation == "get_artifact" and self.expected_sha256 is None:
            raise ValueError("artifact digest required")
        return self


class CatalogReadResponse(_Coordinate):
    sha256: Digest
    size_bytes: ByteCount
    metadata_ref: CatalogID
    artifact_ref: CatalogID | None
    provenance_ref: CatalogID


type CatalogReadPort = Callable[[CatalogReadRequest], CatalogReadResponse]
