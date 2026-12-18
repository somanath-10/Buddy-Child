"""Trusted, project-bound read broker for two approved synthetic fixtures only."""

from dataclasses import dataclass, field
from hashlib import sha256
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from common.catalog import (
    FIXTURE_MANIFEST_ID,
    CatalogDenied,
    CatalogReadRequest,
    CatalogReadResponse,
)
from common.strict_json import decode_json
from integrations.catalogs.package import PackageRegistry
from integrations.catalogs.tool import ToolCatalog

MAX_METADATA_BYTES = 512
MAX_ARTIFACT_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class _Pin:
    mirror: PackageRegistry | ToolCatalog
    sha256: str
    size_bytes: int
    metadata_sha256: str


# Independent of the mirror's bytes and of every value supplied by a caller.
_MANIFEST = MappingProxyType(
    {
        ("package", "fixture_packages", "fixture", "demo_dep", "1.0.0"): _Pin(
            PackageRegistry(),
            "d9d49877e5c3fc2d91a351186fab973798de93c80aee8c26506dad8132a34031",
            35,
            "024ae47c90bd9d4e664718f17fbbdf497a84ed2488c5629de4d23f71cad95019",
        ),
        ("tool", "fixture_tools", "fixture", "demo_tool", "1.0.0"): _Pin(
            ToolCatalog(),
            "0e5ccc77245e39de545e355c0f277ec39c8c619754c1ba10e0795b4d6be9e2a7",
            28,
            "4c3167336c26456a385d8ff30d7542326bd86cd00eb4d79827731c36a3abdbbd",
        ),
    }
)


class _Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    content_type: Literal["text/plain"]
    description: Annotated[str, Field(min_length=1, max_length=256)]


@dataclass(frozen=True, slots=True)
class CatalogBroker:
    """One per trusted project scope. Inject only broker.read into the runner.

    The local fixture cache is ephemeral; its references are not storage credentials.
    """

    project_id: str
    _verified: dict[str, bytes] = field(default_factory=dict, init=False, repr=False, compare=False)

    def read(self, request: CatalogReadRequest) -> CatalogReadResponse:
        try:
            return self._read(CatalogReadRequest.model_validate(request))
        except (ValueError, RecursionError, OSError):
            # Never return provider text, malformed request data or raw bytes in an error.
            raise CatalogDenied("CATALOG_READ_DENIED") from None

    def _read(self, request: CatalogReadRequest) -> CatalogReadResponse:
        key = (request.kind, request.catalog_id, request.namespace, request.name, request.version)
        pin = _MANIFEST.get(key)
        artifact = request.operation == "get_artifact"
        if (
            request.project_id != self.project_id
            or pin is None
            or request.expected_sha256 not in (None, pin.sha256)
            or (artifact and pin.size_bytes > min(request.max_bytes, MAX_ARTIFACT_BYTES))
        ):
            raise CatalogDenied()

        metadata = pin.mirror.metadata()
        if (
            type(metadata) is not bytes
            or not 0 < len(metadata) <= MAX_METADATA_BYTES
            or (not artifact and len(metadata) > request.max_bytes)
        ):
            raise CatalogDenied()
        _Metadata.model_validate(decode_json(metadata))
        if sha256(metadata).hexdigest() != pin.metadata_sha256:
            raise CatalogDenied()

        metadata_ref = f"meta_{pin.metadata_sha256}"
        pending = {metadata_ref: metadata}
        artifact_ref = None
        if artifact:
            payload = pin.mirror.artifact()
            if (
                type(payload) is not bytes
                or len(payload) != pin.size_bytes
                or sha256(payload).hexdigest() != pin.sha256
            ):
                raise CatalogDenied()
            artifact_ref = f"blob_{pin.sha256}"
            pending[artifact_ref] = payload

        result = CatalogReadResponse(
            schema_version=2,
            kind=request.kind,
            catalog_id=request.catalog_id,
            namespace=request.namespace,
            name=request.name,
            version=request.version,
            sha256=pin.sha256,
            size_bytes=pin.size_bytes,
            metadata_ref=metadata_ref,
            artifact_ref=artifact_ref,
            provenance_ref=FIXTURE_MANIFEST_ID,
        )
        self._verified.update(pending)
        return result

    def verified_bytes(self, ref: str) -> bytes:
        """Trusted composition only: resolve a ref issued in this broker's own scope."""
        if ref not in self._verified:
            raise CatalogDenied("CATALOG_READ_DENIED")
        return self._verified[ref]
