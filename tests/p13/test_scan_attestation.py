"""The release must have a complete current scan, not merely a TLS/static pass."""

import hashlib
import json
import os
import re
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from conftest import POSTGRES_IMAGE, ROOT, TEMPORAL_IMAGE

_LOCKS = {
    "python": "uv.lock",
    "web": "apps/web-console/package-lock.json",
    "mobile": "apps/mobile-app/package-lock.json",
}
_RUNTIME = ("edge", "foundation", "learner", "sandbox")
_SUPPORT = ("database", "temporal")
_DIGEST = re.compile("[0-9a-f]{64}")
_REQUIRED_SCANNER = "trivy"
_DB_ORIGIN = "ghcr.io/aquasecurity/trivy-db:2"


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _load(path):
    if path.is_symlink() or not path.is_file():
        pytest.fail(f"P13 security input missing: {path.name}", pytrace=False)
    if path.stat().st_size > 4 * 1024 * 1024:
        pytest.fail(f"P13 security input exceeds bound: {path.name}", pytrace=False)
    raw = path.read_bytes()
    return json.loads(raw), raw


def _lock_count(kind, raw):
    if kind == "python":
        return len(
            {
                (row["name"], row["version"])
                for row in tomllib.loads(raw.decode())["package"]
                if urlsplit(row.get("source", {}).get("registry", "")).hostname
                in {"pypi.org", "www.pypi.org"}
            }
        )
    return len(
        {
            (row.get("name", path.rsplit("node_modules/", 1)[-1]), row["version"])
            for path, row in json.loads(raw)["packages"].items()
            if path
            and row.get("version")
            and urlsplit(row.get("resolved", "")).hostname == "registry.npmjs.org"
        }
    )


def _reviewed(row, label):
    assert row.get("scan_complete") is True, f"{label}: incomplete inventory matching"
    unmatched = row.get("unmatched_components")
    assert type(unmatched) is int and unmatched == 0, f"{label}: unmatched components"
    counts = row.get("counts", {})
    assert {"CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"} == set(counts), label
    assert all(type(x) is int and x >= 0 for x in counts.values()), label
    assert counts["CRITICAL"] == counts["HIGH"] == 0, (
        f"{label}: unresolved HIGH={counts['HIGH']}, CRITICAL={counts['CRITICAL']}"
    )
    assert not counts["UNKNOWN"] or row.get("unclassified_review_complete") is True, (
        f"{label}: unclassified findings not reviewed"
    )


def _supporting_pins(compose):
    sections = re.split(r"(?m)^  ([a-z][a-z-]+):[ \t]*$", compose)
    blocks = dict(zip(sections[1::2], sections[2::2], strict=True))

    def extract(service):
        line = re.search(r"(?m)^    image: (\S+)[ \t]*$", blocks[service])
        assert line is not None
        pinned_ref = line[1]
        assert re.search(r"@sha256:[0-9a-f]{64}$", pinned_ref)
        return pinned_ref

    database = extract("db")
    assert database == extract("child-db"), "separate databases must both be scanned"
    return {"database": database, "temporal": extract("temporal")}


@pytest.mark.gate("P13-T01")
@pytest.mark.unit
def test_distinct_install_pins_bind_to_named_services():
    database = "postgres:sample@sha256:" + "a" * 64
    temporal = "temporal:sample@sha256:" + "b" * 64
    compose = (
        f"services:\n  db:\n    image: {database}\n  temporal:\n    image: {temporal}\n"
        f"  child-db:\n    image: {database}\nvolumes:\n  test:\n"
    )
    assert _supporting_pins(compose) == {"database": database, "temporal": temporal}
    with pytest.raises(AssertionError, match="both be scanned"):
        _supporting_pins(
            compose.replace(
                f"child-db:\n    image: {database}", f"child-db:\n    image: {temporal}"
            )
        )


@pytest.mark.gate("P13-T01")
@pytest.mark.security
@pytest.mark.contract
def test_release_bound_to_fresh_complete_dependency_and_image_scan(record_property):
    report_path = os.environ.get("BUDDY_P13_SECURITY_REPORT")
    inventory_path = os.environ.get("BUDDY_P13_SBOM_DIR")
    if not report_path or not inventory_path:
        pytest.fail(
            "P13 requires a fresh scan of all four prepared images; see P13-Local-Release.md",
            pytrace=False,
        )
    report, report_raw = _load(Path(report_path))
    assert report.get("schema_version") == 2, "scan all four prepared runtime images using v2"
    frozen = os.environ.get("BUDDY_P13_CANDIDATE_JSON")
    if frozen:
        candidate, _ = _load(Path(frozen))
        assert report["release_source_sha256"] == candidate["release_source_sha256"], (
            "source changed since scan and source review"
        )
    else:
        assert _DIGEST.fullmatch(report["release_source_sha256"])
    scanner = report["scanner"]
    assert scanner["name"] == _REQUIRED_SCANNER and scanner["version"] == "0.77.0"
    assert scanner["db_origin"] == _DB_ORIGIN and _DIGEST.fullmatch(scanner["db_sha256"])
    assert (
        scanner.get("public_coordinates_only") is True and scanner.get("offline_matching") is True
    )
    now = datetime.now(UTC)
    ad_time = datetime.fromisoformat(scanner["db_updated_at"])
    scan_time = datetime.fromisoformat(report["checked_at"])
    assert now - timedelta(hours=48) <= ad_time <= scan_time <= now + timedelta(minutes=2), (
        "P13 security report or advisory database is stale"
    )
    static = report["static"]
    secret_findings = static.get("secret_findings")
    unresolved_findings = static.get("unresolved_high_critical")
    assert (
        static.get("secret_scan_complete") is True
        and type(secret_findings) is int
        and secret_findings == 0
    )
    assert (
        static.get("source_review_complete") is True
        and type(unresolved_findings) is int
        and unresolved_findings == 0
    )
    assert report["compose_sha256"] == _sha(
        (ROOT / "infrastructure/compose/compose.yml").read_bytes()
    )
    assert set(report["locks"]) == set(_LOCKS)
    for kind, relative in _LOCKS.items():
        raw = (ROOT / relative).read_bytes()
        row = report["locks"][kind]
        assert row["source_sha256"] == _sha(raw), f"{kind}: lock changed since scan"
        assert row["matched_components"] == _lock_count(kind, raw) > 0, kind
        _reviewed(row, f"{kind} dependency lock")

    sbom_dir = Path(inventory_path)
    assert set(report["runtime"]) == set(_RUNTIME)
    runtime = {}
    platforms = set()
    for target in _RUNTIME:
        path = sbom_dir / f"{target}.cdx.json"
        sbom, sbom_raw = _load(path)
        props = {x["name"]: x["value"] for x in sbom["metadata"]["properties"]}
        row = report["runtime"][target]
        assert row["sbom_sha256"] == _sha(sbom_raw), f"{target}: runtime inventory changed"
        assert row["oci_descriptor_digest"] == props["buddy:oci-descriptor-digest"]
        assert row["local_image_id"] == props["buddy:local-image-id"]
        assert row["platform"] == props["buddy:platform"]
        platforms.add(row["platform"])
        assert row["pinned_base"] == props["buddy:pinned-base"]
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", row["oci_descriptor_digest"])
        assert row["os_inventory_matches_scanned_image"] is True
        public_count = sum(
            item["name"].lower() not in {"buddy-foundation", "buddy_foundation"}
            for item in sbom["components"]
        )
        assert row["matched_components"] == public_count > 0, target
        _reviewed(row, f"{target} runtime image")
        runtime[target] = {
            "sbom_sha256": row["sbom_sha256"],
            "local_id": row["local_image_id"],
            "descriptor_digest": row["oci_descriptor_digest"],
        }

    compose = (ROOT / "infrastructure/compose/compose.yml").read_text()
    assert set(report["supporting_images"]) == set(_SUPPORT)
    pins = _supporting_pins(compose)
    assert pins == {"database": POSTGRES_IMAGE, "temporal": TEMPORAL_IMAGE}, (
        "all standalone and Compose integration fixtures must use the scanned support pins"
    )
    assert len(platforms) == 1
    for service in _SUPPORT:
        row = report["supporting_images"][service]
        assert row["pinned_ref"] == pins[service], f"{service}: supporting image scan was swapped"
        assert row["platform"] in platforms
        assert type(row["matched_components"]) is int and row["matched_components"] > 0
        _reviewed(row, f"{service} supporting image")
    assert report.get("status") == "PASS", "security review not complete"

    record_property("locked_dependency_sets_scanned", len(_LOCKS))
    record_property("runtime_images_bound_to_current_inventory", len(_RUNTIME))
    record_property("pinned_supporting_images_scanned", len(_SUPPORT))
    record_property("advisory_sha256", scanner["db_sha256"])
    record_property(
        "security_scan_attestation",
        {
            "report_sha256": _sha(report_raw),
            "release_source_sha256": report["release_source_sha256"],
            "runtime": runtime,
        },
    )


@pytest.mark.gate("P13-T01")
@pytest.mark.unit
def test_version_two_scan_requires_exact_sources_and_all_four_images(tmp_path, monkeypatch):
    source = "a" * 64
    now = datetime.now(UTC)
    reviewed = {
        "scan_complete": True,
        "unmatched_components": 0,
        "counts": {level: 0 for level in ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")},
    }
    candidate = tmp_path / "candidate.json"
    candidate.write_text(json.dumps({"release_source_sha256": source}))
    compose = (ROOT / "infrastructure/compose/compose.yml").read_bytes()
    report = {
        "schema_version": 2,
        "status": "PASS",
        "checked_at": now.isoformat(),
        "release_source_sha256": source,
        "compose_sha256": _sha(compose),
        "scanner": {
            "name": "trivy",
            "version": "0.77.0",
            "db_origin": _DB_ORIGIN,
            "db_sha256": "b" * 64,
            "db_updated_at": now.isoformat(),
            "public_coordinates_only": True,
            "offline_matching": True,
        },
        "static": {
            "secret_scan_complete": True,
            "secret_findings": 0,
            "source_review_complete": True,
            "unresolved_high_critical": 0,
        },
        "locks": {
            kind: {
                **reviewed,
                "source_sha256": _sha(raw),
                "matched_components": _lock_count(kind, raw),
            }
            for kind, path in _LOCKS.items()
            for raw in [(ROOT / path).read_bytes()]
        },
        "runtime": {},
        "supporting_images": {
            service: {
                **reviewed,
                "pinned_ref": pin,
                "matched_components": 1,
                "platform": "linux/arm64",
            }
            for service, pin in _supporting_pins(compose.decode()).items()
        },
    }
    for family in _RUNTIME:
        digest = "sha256:" + _sha(family.encode())
        pins = {
            "local_image_id": digest,
            "oci_descriptor_digest": digest,
            "platform": "linux/arm64",
            "pinned_base": "synthetic:base@" + digest,
        }
        raw = json.dumps(
            {
                "metadata": {
                    "properties": [
                        {"name": "buddy:" + field.replace("_", "-"), "value": value}
                        for field, value in pins.items()
                    ]
                },
                "components": [{"name": "synthetic-public-package"}],
            }
        ).encode()
        (tmp_path / f"{family}.cdx.json").write_bytes(raw)
        report["runtime"][family] = {
            **reviewed,
            **pins,
            "sbom_sha256": _sha(raw),
            "os_inventory_matches_scanned_image": True,
            "matched_components": 1,
        }
    monkeypatch.setenv("BUDDY_P13_CANDIDATE_JSON", str(candidate))
    monkeypatch.setenv("BUDDY_P13_SBOM_DIR", str(tmp_path))
    path = tmp_path / "synthetic-security-report.json"
    monkeypatch.setenv("BUDDY_P13_SECURITY_REPORT", str(path))
    path.write_text(json.dumps(report))
    observed = {}
    test_release_bound_to_fresh_complete_dependency_and_image_scan(observed.__setitem__)
    assert observed["security_scan_attestation"]["report_sha256"] == _sha(path.read_bytes())
    path.write_text(json.dumps({**report, "release_source_sha256": "c" * 64}))
    with pytest.raises(AssertionError, match="source changed since scan"):
        test_release_bound_to_fresh_complete_dependency_and_image_scan(observed.__setitem__)
    sandbox = report["runtime"]["sandbox"]
    sandbox["counts"] = {**sandbox["counts"], "UNRECOGNIZED": 1}
    path.write_text(json.dumps(report))
    with pytest.raises(AssertionError, match="sandbox runtime image"):
        test_release_bound_to_fresh_complete_dependency_and_image_scan(observed.__setitem__)
    sandbox["counts"].pop("UNRECOGNIZED")
    sandbox["counts"]["HIGH"] = 1
    path.write_text(json.dumps(report))
    with pytest.raises(AssertionError, match="unresolved HIGH=1"):
        test_release_bound_to_fresh_complete_dependency_and_image_scan(observed.__setitem__)
    sandbox["counts"]["HIGH"] = 0
    report["runtime"]["sandbox"]["sbom_sha256"] = "d" * 64
    path.write_text(json.dumps(report))
    with pytest.raises(AssertionError, match="sandbox: runtime inventory changed"):
        test_release_bound_to_fresh_complete_dependency_and_image_scan(observed.__setitem__)
