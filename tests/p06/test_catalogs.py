import json
import socket
import subprocess
from hashlib import sha256

import pytest
from conftest import ROOT
from jsonschema import Draft202012Validator

from agent_runtime.egress_proxy import read_catalog
from buddy import capability_registry
from common.catalog import CatalogDenied, CatalogReadRequest
from integrations.catalogs import MAX_ARTIFACT_BYTES, MAX_METADATA_BYTES, CatalogBroker
from integrations.catalogs.package import PackageRegistry
from integrations.catalogs.tool import ToolCatalog

pytestmark = [pytest.mark.unit, pytest.mark.contract]
PROJECT = "project_fixture"


def request_for(kind, name, payload):
    return CatalogReadRequest(
        schema_version=2,
        project_id=PROJECT,
        kind=kind,
        catalog_id=f"fixture_{kind}s",
        namespace="fixture",
        name=name,
        version="1.0.0",
        operation="get_artifact",
        expected_sha256=sha256(payload).hexdigest(),
        max_bytes=len(payload),
    )


PACKAGE = request_for("package", "demo_dep", b"buddy synthetic dependency payload\n")
TOOL = request_for("tool", "demo_tool", b"buddy synthetic tool record\n")


def validate_wire(contract, dto):
    schema = json.loads((ROOT / "contracts" / f"catalog-{contract}.schema.json").read_text())
    Draft202012Validator(schema).validate(dto.model_dump(mode="json"))


def unexpected(*args, **kwargs):
    pytest.fail("unapproved operation reached")


@pytest.fixture(autouse=True)
def no_side_effects(monkeypatch):
    manifests = ("REGISTRY", "RUNTIME_REGISTRY")
    before = {name: dict(getattr(capability_registry, name)) for name in manifests}
    with monkeypatch.context() as patch:
        patch.setattr(socket, "socket", unexpected)
        patch.setattr(socket, "getaddrinfo", unexpected)
        patch.setattr(subprocess, "Popen", unexpected)
        yield
    for name, snapshot in before.items():
        registry = getattr(capability_registry, name)
        assert dict(registry) == snapshot, name
        assert "demo_tool" not in registry, name
        for profile in registry.values():
            assert "demo_tool" not in profile.allowed_tool_ids, name


@pytest.mark.gate("P06-T07")
@pytest.mark.parametrize("query", [PACKAGE, TOOL], ids=["package", "tool"])
def test_p06_t07_scoped_metadata_then_verified_artifact(query, monkeypatch, record_property):
    broker = CatalogBroker(PROJECT)
    other = CatalogBroker("other_project")
    metadata = query.model_copy(
        update={"operation": "metadata", "expected_sha256": None, "max_bytes": 512}
    )
    validate_wire("request", metadata)
    with monkeypatch.context() as patch:
        patch.setattr(PackageRegistry, "artifact", unexpected)
        patch.setattr(ToolCatalog, "artifact", unexpected)
        info = read_catalog(broker.read, metadata)
    validate_wire("result", info)
    assert info.artifact_ref is None
    assert info.sha256 == query.expected_sha256
    assert info.size_bytes == query.max_bytes
    assert info.provenance_ref == "fixture_manifest_v1"
    raw = broker.verified_bytes(info.metadata_ref)
    assert info.metadata_ref == f"meta_{sha256(raw).hexdigest()}"
    assert json.loads(raw)["content_type"] == "text/plain"
    assert json.loads(raw)["description"] not in info.model_dump_json()
    with pytest.raises(CatalogDenied):
        broker.verified_bytes(f"blob_{info.sha256}")

    validate_wire("request", query)
    result = read_catalog(broker.read, query)
    validate_wire("result", result)
    assert result == info.model_copy(update={"artifact_ref": f"blob_{info.sha256}"})
    payload = broker.verified_bytes(result.artifact_ref)
    assert len(payload) == result.size_bytes
    assert sha256(payload).hexdigest() == result.sha256
    assert read_catalog(broker.read, query) == result
    for ref in (result.artifact_ref, result.metadata_ref):
        with pytest.raises(CatalogDenied):
            other.verified_bytes(ref)
    record_property("verified_sha256", result.sha256)
    record_property("verified_bytes", len(payload))
    record_property("provenance", result.provenance_ref)


@pytest.mark.gate("P06-T04")
@pytest.mark.gate("P06-T08")
@pytest.mark.security
@pytest.mark.parametrize("query", [PACKAGE, TOOL], ids=["package", "tool"])
def test_p06_t08_denied_before_mirror_access(query, monkeypatch, record_property):
    for mirror in (PackageRegistry, ToolCatalog):
        monkeypatch.setattr(mirror, "metadata", unexpected)
        monkeypatch.setattr(mirror, "artifact", unexpected)
    broker = CatalogBroker(PROJECT)
    mutations = [
        {"schema_version": 1},
        {"schema_version": 2.0},
        {"project_id": "other_project"},
        {"kind": "unknown"},
        {"catalog_id": "obsolete_catalog"},
        {"catalog_id": "https://example.invalid"},
        {"namespace": "other"},
        {"name": "unapproved"},
        {"name": "../demo_dep"},
        {"version": "latest"},
        {"version": "1.0.1"},
        {"version": "*"},
        {"max_bytes": query.max_bytes - 1},
        {"max_bytes": True},
        {"max_bytes": 0},
        {"max_bytes": 100_000_001},
        {"expected_sha256": None},
        {"expected_sha256": "e" * 64},
        {"operation": "metadata", "expected_sha256": "e" * 64},
        {"url": "https://example.invalid"},
        {"redirect": "https://example.invalid"},
        {"method": "POST"},
        {"mount": "fixture"},
        {"script": "untrusted"},
        *({"operation": op} for op in ("write", "upload", "install", "activate", "register")),
    ]
    for mutation in mutations:
        # Pydantic's model_copy can bypass construction validation. The broker may not.
        with pytest.raises(CatalogDenied, match="^CATALOG_READ_DENIED$"):
            broker.read(query.model_copy(update=mutation))
    record_property("rejected_before_mirror_access", len(mutations))


@pytest.mark.gate("P06-T08")
@pytest.mark.security
@pytest.mark.parametrize("query,mirror", [(PACKAGE, PackageRegistry), (TOOL, ToolCatalog)])
def test_p06_t08_integrity_and_limits_before_storage(query, mirror, monkeypatch):
    original_metadata = mirror().metadata()
    meta_ref = f"meta_{sha256(original_metadata).hexdigest()}"
    blob_ref = f"blob_{query.expected_sha256}"
    broker = CatalogBroker(PROJECT)

    def denied(command):
        with pytest.raises(CatalogDenied, match="^CATALOG_READ_DENIED$"):
            read_catalog(broker.read, command)
        for ref in (meta_ref, blob_ref):
            with pytest.raises(CatalogDenied):
                broker.verified_bytes(ref)

    denied(
        query.model_copy(update={"operation": "metadata", "max_bytes": len(original_metadata) - 1})
    )
    for invalid in (
        b"x" * MAX_METADATA_BYTES + b"x",
        b'{"content_type":"text/plain","description":"different"}',
        b'{"description":"ok","description":"duplicate","content_type":"text/plain"}',
        b'{"content_type":"text/plain","description":"ok","install":true}',
        b'{"content_type":"text/plain","description":"ok","dependencies":["https://example.invalid"]}',
        b"\xff",
    ):
        with monkeypatch.context() as patch:
            patch.setattr(mirror, "metadata", lambda self, body=invalid: body)
            patch.setattr(mirror, "artifact", unexpected)
            denied(query)
    for invalid in (b"x" * query.max_bytes, b"x" * (MAX_ARTIFACT_BYTES + 1), b"", None):
        with monkeypatch.context() as patch:
            patch.setattr(mirror, "artifact", lambda self, body=invalid: body)
            denied(query.model_copy(update={"max_bytes": 100_000_000}))

    def unavailable(self):
        raise OSError("untrusted provider error")

    monkeypatch.setattr(mirror, "artifact", unavailable)
    denied(query)


@pytest.mark.gate("P06-T08")
@pytest.mark.security
def test_p06_t08_injected_reader_rejects_mismatched_results():
    valid = CatalogBroker(PROJECT).read(PACKAGE)

    class WrongReply:
        def __init__(self, change):
            self.change = change

        def read(self, request):
            return valid.model_copy(update=self.change)

    for change in (
        {"kind": "tool"},
        {"catalog_id": "other"},
        {"namespace": "other"},
        {"name": "other"},
        {"version": "2.0.0"},
        {"sha256": "f" * 64},
        {"artifact_ref": None},
        {"artifact_ref": "blob_" + "0" * 64},
        {"metadata_ref": "demo_tool"},
        {"provenance_ref": "obsolete_manifest"},
        {"size_bytes": PACKAGE.max_bytes + 1},
        {"activate": True},
    ):
        with pytest.raises(CatalogDenied):
            read_catalog(WrongReply(change).read, PACKAGE)
