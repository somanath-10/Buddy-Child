"""Verify exact full local gate evidence; never authorize promotion or deployment."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from run_gates import (
    MAX_SCAN_BYTES,
    RELEASE_FAMILIES,
    ROOT,
    read_manifest,
    read_pinned,
    select,
    source_sha256,
)

_SCAN_TEST = (
    "tests/p13/test_scan_attestation.py::"
    "test_release_bound_to_fresh_complete_dependency_and_image_scan"
)
_IMAGE_TEST = (
    "tests/test_foundation.py::test_p13_t06_fresh_pinned_images_and_nondestructive_recreate"
)
_SANDBOX_TEST = "tests/security/test_sandbox.py::test_p06_real_independent_calc"
_ANDROID_TEST = (
    "tests/p12/test_native.py::test_p12_android_voice_readback_commit_and_exact_approval"
)

_MAX_RECORD = 1_048_576
_FIXTURE_SEAL_DOMAIN = b"buddy/p13/local-evidence/v1\x00"


def _object(path: Path, limit: int = _MAX_RECORD) -> tuple[dict[str, Any], bytes]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("evidence must be a regular file, not a symlink")
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversized gate record")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("invalid gate record")
    return value, raw


def _runtime_inventory(directory: Path, records: object) -> dict[str, dict[str, str]]:
    if not isinstance(records, dict) or set(records) != set(RELEASE_FAMILIES):
        raise ValueError("actual runtime inventory missing")
    if (directory / "inventories").is_symlink():
        raise ValueError("runtime inventory directory is a symlink")
    sealed = {}
    for family, claim in sorted(records.items()):
        if not isinstance(claim, dict):
            raise ValueError("invalid runtime inventory claim")
        inventory, raw = _object(directory / "inventories" / f"{family}.cdx.json")
        metadata = inventory["metadata"]
        component = metadata["component"]
        properties = metadata["properties"]
        exact = ("buddy:oci-descriptor-digest", "buddy:local-image-id")
        actual = {p["name"]: p["value"] for p in properties if p["name"] in exact}
        digest = hashlib.sha256(raw).hexdigest()
        if (
            inventory.get("bomFormat") != "CycloneDX"
            or inventory.get("specVersion") != "1.6"
            or component.get("name") != family
            or component.get("type") != "container"
            or component.get("version") != claim.get("local_id")
            or not isinstance(inventory.get("components"), list)
            or type(claim.get("components")) is not int
            or claim["components"] != len(inventory["components"])
            or claim["components"] < 4
            or digest != claim.get("sbom_sha256")
            or actual.get(exact[0]) != claim.get("descriptor_digest")
            or actual.get(exact[1]) != claim.get("local_id")
            or not all(
                re.fullmatch(r"sha256:[0-9a-f]{64}", actual.get(field, "")) for field in exact
            )
        ):
            raise ValueError("runtime inventory and accepted gate evidence disagree")
        sealed[family] = {
            "sbom_sha256": digest,
            "local_id": actual[exact[1]],
            "descriptor_digest": actual[exact[0]],
        }
    return sealed


def _observation(record: dict[str, Any], emitter: str, prop: str) -> Any:
    if emitter not in record["test_nodeids"]:
        raise ValueError(f"required observation test absent: {prop}")
    observed = [
        item["values"][prop]
        for item in record.get("observations", [])
        if item.get("test") == emitter and prop in item.get("values", {})
    ]
    if len(observed) != 1:
        raise ValueError(f"observation missing or ambiguous: {prop}")
    return observed[0]


def _scan_binding(record: dict[str, Any]) -> dict[str, Any]:
    if _SCAN_TEST not in record["test_nodeids"]:
        raise ValueError("security scan test absent from P13-T01")
    binding = _observation(record, _SCAN_TEST, "security_scan_attestation")
    if not isinstance(binding, dict):
        raise ValueError("invalid security scan attestation observation")
    report_sha = binding.get("report_sha256")
    if (
        set(binding) != {"report_sha256", "release_source_sha256", "runtime"}
        or not isinstance(report_sha, str)
        or not re.fullmatch(r"[0-9a-f]{64}", report_sha)
    ):
        raise ValueError("invalid security scan attestation observation")
    return binding


def verify(directory: Path, phase: str, *, historical: bool = False) -> dict[str, object]:
    if (phase, historical) not in {("P12", True), ("P13", False)}:
        raise ValueError("unexpected acceptance phase")
    if directory.is_symlink():
        raise ValueError("evidence directory must not be a symlink")
    all_gates = read_manifest()
    gates = {gate["id"]: gate for gate in select(all_gates, "regression", phase)}
    actual = {path.stem for path in directory.glob("P??-T??.json")}
    optional = {gate["id"] for gate in all_gates.values() if not gate["mandatory"]}
    if not set(gates) <= actual or actual - set(gates) - optional:
        raise ValueError("gate inventory incomplete or unexpected")
    for gate in actual & optional:
        record, _ = _object(directory / (gate + ".json"))
        if record.get("id") != gate or record.get("status") != "NOT RUN":
            raise ValueError("optional integration/research is outside this release")
    expected_source = None if historical else source_sha256(ROOT)
    pinned = {} if historical else read_pinned()
    context = None
    records = []
    android = False
    inventory: dict[str, dict[str, str]] = {}
    scan: dict[str, Any] = {}
    sandbox_id = None
    candidate: dict[str, Any] = {}
    expected_bundle = expected_report = None
    if phase == "P13" and not historical:
        candidate, manifest_raw = _object(directory / "candidate.json", 8192)
        report, report_raw = _object(directory / "security-scan.json", MAX_SCAN_BYTES)
        expected_bundle = hashlib.sha256(manifest_raw).hexdigest()
        expected_report = hashlib.sha256(report_raw).hexdigest()
        if report.get("schema_version") != 2 or report.get("status") != "PASS":
            raise ValueError("no passing version 2 security report in this release bundle")
        if (
            candidate.get("release_source_sha256") != expected_source
            or report.get("release_source_sha256") != expected_source
        ):
            raise ValueError("prepared candidate or security report differs from sealed source")
    seen_tests: set[str] = set()
    for gate, contract in sorted(gates.items()):
        record, raw = _object(directory / (gate + ".json"))
        key = (
            record.get("timestamp_utc"),
            record.get("command"),
            record.get("platform"),
            record.get("python"),
            record.get("release_run_id") if not historical else None,
            record.get("source_commit") if not historical else None,
        )
        count = record.get("collected")
        if (
            not isinstance(key[0], str)
            or not key[0]
            or not isinstance(key[1], list)
            or key[1][-1:] != ["tests"]
            or type(count) is not int
            or count < 1
            or any(
                type(record.get(k)) is not int or record[k] != count for k in ("executed", "passed")
            )
            or any(
                type(record.get(k)) is not int or record[k] != 0
                for k in ("failed", "skipped", "pytest_exit")
            )
            or record.get("id") != gate
            or record.get("status") != "PASS"
            or record.get("runner") != "regression"
            or record.get("selection") != phase
            or record.get("mandatory") is not True
            or record.get("fake_adapters") is not True
            or record.get("protected_writes") is not False
            or record.get("learner_l0") is not False
            or record.get("requirements") != contract["requirements"]
        ):
            raise ValueError(f"not cleanly executed: {gate}")
        if context is not None and context != key:
            raise ValueError("mixed regression runs")
        context = key
        if not historical:
            nodeids = record.get("test_nodeids")
            if (
                not isinstance(nodeids, list)
                or len(nodeids) != count
                or not all(isinstance(node, str) and node.startswith("tests/") for node in nodeids)
                or sorted(set(nodeids)) != nodeids
                or not set(pinned.get(gate, [])) <= set(nodeids)
                or record.get("release_source_sha256") != expected_source
                or record.get("release_source_unchanged") is not True
                or record.get("release_candidate_sha256") != expected_bundle
                or record.get("release_scan_snapshot_sha256") != expected_report
                or not isinstance(key[4], str)
                or not re.fullmatch(r"[0-9a-f]{32}", key[4])
                or not isinstance(key[5], str)
                or not re.fullmatch(r"[0-9a-f]{40}", key[5])
                or record.get("source_tree_clean") is not True
            ):
                raise ValueError(f"release input or collection mismatch: {gate}")
            seen_tests.update(nodeids)
        if gate == "P13-T01" and not historical:
            scan = _scan_binding(record)
        if gate == "P13-T06" and not historical:
            observed = _observation(record, _IMAGE_TEST, "actual_local_runtime_images")
            inventory = _runtime_inventory(directory, observed)
            if observed != candidate.get("runtime"):
                raise ValueError("tested runtime differs from the prepared candidate")
        if gate == "P06-T01" and phase == "P13" and not historical:
            sandbox_id = _observation(record, _SANDBOX_TEST, "fixture_image_sha256")
        if gate == "P12-T07":
            android = any(
                item.get("test") == _ANDROID_TEST
                and type(item.get("values", {}).get("real_android_sdk")) is int
                and item["values"]["real_android_sdk"] >= 28
                and type(item["values"].get("verified_external_effects")) is int
                and item["values"]["verified_external_effects"] == 0
                for item in record.get("observations", [])
            ) and (historical or _ANDROID_TEST in record["test_nodeids"])
        records.append({"id": gate, "sha256": hashlib.sha256(raw).hexdigest()})
    if not android:
        raise ValueError("actual Android acceptance missing")
    if phase == "P13" and not historical:
        if not inventory or scan.get("runtime") != inventory:
            raise ValueError("P13-T01 scanned runtime does not match exact P13-T06 inventory")
        if f"sha256:{sandbox_id}" != inventory["sandbox"]["local_id"]:
            raise ValueError("scanned sandbox does not match the sandbox physically tested")
        if scan.get("release_source_sha256") != expected_source or expected_report != scan.get(
            "report_sha256"
        ):
            raise ValueError(
                "security report does not match the sealed source and scan observation"
            )
    assert context is not None
    return {
        "schema_version": 1,
        "scope": "historical_local_regression" if historical else "synthetic_local_evidence_only",
        "phase": phase,
        "timestamp_utc": context[0],
        "platform": context[2],
        "python": context[3],
        "source_sha256": None if historical else expected_source,
        **({"release_run_id": context[4], "source_commit": context[5]} if not historical else {}),
        **({"candidate_sha256": expected_bundle} if expected_bundle else {}),
        "mandatory_gates": len(records),
        "distinct_test_cases": None if historical else len(seen_tests),
        "runtime_inventory_sha256": {
            family: row["sbom_sha256"] for family, row in inventory.items()
        },
        **({"security_scan_attestation_sha256": scan["report_sha256"]} if scan else {}),
        "actual_android_gate": android,
        "real_external_effects_authorized": False,
        "owner_release_signoff": "PENDING_SEPARATE_OWNER_DECISION",
        "deploy_authorized": False,
        "gates": records,
    }


def _seal_bytes(result: dict[str, object]) -> bytes:
    return (json.dumps(result, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _verify_fixture_signature(
    directory: Path, result: dict[str, object], public_key_hex: str, signature_hex: str
) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", public_key_hex) or not re.fullmatch(
        r"[0-9a-f]{128}", signature_hex
    ):
        raise ValueError("fixture public key or signature has invalid encoding")
    _, raw = _object(directory / "release-evidence.json")
    if raw != _seal_bytes(result):
        raise ValueError("signed manifest differs from the freshly reconstructed P13 evidence")
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
    try:
        key.verify(bytes.fromhex(signature_hex), _FIXTURE_SEAL_DOMAIN + raw)
    except InvalidSignature:
        raise ValueError("fixture provenance signature did not verify") from None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--historical-p12", action="store_true")
    parser.add_argument("--fixture-signature-hex", help="detached Ed25519 fixture signature")
    parser.add_argument("--trusted-fixture-key-hex", help="independently supplied public key")
    args = parser.parse_args()
    signed = args.fixture_signature_hex is not None or args.trusted_fixture_key_hex is not None
    if signed and (
        args.fixture_signature_hex is None
        or args.trusted_fixture_key_hex is None
        or args.historical_p12
        or args.output is not None
    ):
        parser.error("fixture verification needs both public inputs and a read-only P13 bundle")
    phase = "P12" if args.historical_p12 else "P13"
    try:
        result = verify(args.directory, phase, historical=args.historical_p12)
        if not args.historical_p12 and result["source_sha256"] != source_sha256(ROOT):
            raise ValueError("release inputs changed during sealing")
        if signed:
            _verify_fixture_signature(
                args.directory, result, args.trusted_fixture_key_hex, args.fixture_signature_hex
            )
            print("Fixture key verified for these exact evidence bytes; not owner signoff")
        if args.output:
            if args.output.is_symlink() or args.output.name.startswith("P"):
                raise ValueError("invalid release evidence destination")
            with args.output.open("xb") as out:
                out.write(_seal_bytes(result))
        print(
            f"{phase} verified local regressions: {result['mandatory_gates']}; deployment not authorized"
        )
        return 0
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        print("Release evidence refused: " + str(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
