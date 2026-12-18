"""Typed local reads only: no transport, URL or action interface in the runner."""

from re import fullmatch

from common.catalog import (
    FIXTURE_MANIFEST_ID,
    CatalogDenied,
    CatalogReadPort,
    CatalogReadRequest,
    CatalogReadResponse,
)


def read_catalog(port: CatalogReadPort, request: CatalogReadRequest) -> CatalogReadResponse:
    """Accept only a response bound to the specific read, never raw catalog text."""
    try:
        query = CatalogReadRequest.model_validate(request)
        result = CatalogReadResponse.model_validate(port(query))
    except (ValueError, OSError):
        raise CatalogDenied("CATALOG_READ_DENIED") from None
    artifact = query.operation == "get_artifact"
    if (
        result.kind != query.kind
        or result.catalog_id != query.catalog_id
        or result.namespace != query.namespace
        or result.name != query.name
        or result.version != query.version
        or query.expected_sha256 not in (None, result.sha256)
        or result.provenance_ref != FIXTURE_MANIFEST_ID
        or not fullmatch(r"meta_[0-9a-f]{64}", result.metadata_ref)
        or result.artifact_ref != (f"blob_{result.sha256}" if artifact else None)
        or (artifact and result.size_bytes > query.max_bytes)
    ):
        raise CatalogDenied("CATALOG_RESULT_MISMATCH")
    return result
