import hashlib
import importlib
import json
import subprocess
import sys
from datetime import UTC, datetime

import pytest
from conftest import ROOT, run
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def _script(*extra):
    return subprocess.run(
        [sys.executable, "scripts/seal_release.py", *map(str, extra)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=25,
    )


@pytest.mark.gate("P13-T12")
@pytest.mark.contract
def test_p13_t12_prior_real_gates_and_source_traceability(tmp_path, record_property):
    result = run([sys.executable, "scripts/check_package.py"])
    assert "PACKAGE CHECK: PASS" in result
    output = tmp_path / "prior.json"
    verified = _script(ROOT / "evidence/P12", "--historical-p12", "--output", output)
    assert verified.returncode == 0, verified.stdout
    prior = json.loads(output.read_bytes())
    assert prior["mandatory_gates"] == 140 and prior["actual_android_gate"] is True
    assert prior["deploy_authorized"] is False
    original = output.read_bytes()
    overwrite = _script(ROOT / "evidence/P12", "--historical-p12", "--output", output)
    assert overwrite.returncode != 0 and output.read_bytes() == original
    graph = json.loads((ROOT / "traceability/requirements.json").read_bytes())
    gates = json.loads((ROOT / "traceability/gates.json").read_bytes())["gates"]
    mandatory = {gate["id"] for gate in gates if gate["mandatory"]}
    audits = {
        r["id"]: r for r in graph["principles_and_audit_and_extensions"] if r["id"].startswith("F")
    }
    assert len(mandatory) == 152
    assert set(audits) == {f"F{i:02d}" for i in range(1, 15)}
    assert all(set(requirement["gates"]) & mandatory for requirement in audits.values())
    record_property("historical_real_mandatory_gates", prior["mandatory_gates"])
    record_property(
        "source_subrequirements_mapped", sum(len(c["requirements"]) for c in graph["components"])
    )
    record_property("audit_fix_mappings", len(audits))


def _check_detached_fixture_cli(dataset, accepted, module, monkeypatch, capsys):
    # Construct the independent test signer's wire bytes without using the verifier's helper.
    prefix = b"buddy/p13/local-evidence/v1\x00"
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes_raw().hex()
    artifact = dataset / "release-evidence.json"
    raw = (json.dumps(accepted, indent=2, sort_keys=True) + "\n").encode()
    signature = signer.sign(prefix + raw).hex()
    with monkeypatch.context() as cmd:

        def check(key, proof):
            cmd.setattr(
                sys,
                "argv",
                [
                    "seal_release.py",
                    str(dataset),
                    "--trusted-fixture-key-hex",
                    key,
                    "--fixture-signature-hex",
                    proof,
                ],
            )
            code = module.main()
            return code, capsys.readouterr().out

        # Ensure the verification entry point consumes the same bytes the normal CLI emits.
        cmd.setattr(sys, "argv", ["seal_release.py", str(dataset), "--output", str(artifact)])
        assert module.main() == 0 and artifact.read_bytes() == raw
        capsys.readouterr()
        code, summary = check(public, signature)
        assert code == 0 and "not owner signoff" in summary
        for key, proof in (
            (Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex(), signature),
            (public, signer.sign(b"some-other-fixture\x00" + raw).hex()),
            (public, signer.sign(prefix + raw + b" ").hex()),
            (public, "abc"),
            ("", signature),
        ):
            assert check(key, proof)[0] == 1
            assert artifact.read_bytes() == raw

        # Even a valid signature from the supplied key cannot authorize a different action.
        for other in (
            raw + b" ",
            raw.replace(b'"deploy_authorized": false', b'"deploy_authorized": true'),
        ):
            artifact.write_bytes(other)
            code, summary = check(public, signer.sign(prefix + other).hex())
            assert code == 1 and "differs from the freshly reconstructed P13 evidence" in summary
        artifact.write_bytes(raw)
        gate = dataset / "P00-T01.json"
        original = gate.read_bytes()
        gate.write_bytes(original + b" ")
        assert check(public, signature)[0] == 1
        gate.write_bytes(original)
        assert check(public, signature)[0] == 0


@pytest.mark.gate("P13-T12")
@pytest.mark.security
def test_p13_t12_seal_rejects_missing_skipped_mixed_and_stale_evidence(
    tmp_path, monkeypatch, record_property, capsys
):
    dataset = tmp_path / "synthetic-seal-negative-inputs"
    dataset.mkdir()
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    module = importlib.import_module("seal_release")
    sha = "1" * 64
    monkeypatch.setattr(module, "source_sha256", lambda _root: sha)
    monkeypatch.setattr(module, "read_pinned", lambda: {})
    manifest = json.loads((ROOT / "traceability/gates.json").read_bytes())["gates"]
    at = datetime.now(UTC).isoformat()
    claims = {}
    inventories = dataset / "inventories"
    inventories.mkdir()
    for family in ("foundation", "learner", "edge", "sandbox"):
        image = "sha256:" + hashlib.sha256(f"fixture-image:{family}".encode()).hexdigest()
        descriptor = "sha256:" + hashlib.sha256(f"fixture-descriptor:{family}".encode()).hexdigest()
        blob = json.dumps(
            {
                "bomFormat": "CycloneDX",
                "specVersion": "1.6",
                "components": [{"name": f"fixture-{n}"} for n in range(4)],
                "metadata": {
                    "component": {"type": "container", "name": family, "version": image},
                    "properties": [
                        {"name": "buddy:oci-descriptor-digest", "value": descriptor},
                        {"name": "buddy:local-image-id", "value": image},
                    ],
                },
            }
        ).encode()
        (inventories / f"{family}.cdx.json").write_bytes(blob)
        claims[family] = {
            "local_id": image,
            "descriptor_digest": descriptor,
            "components": 4,
            "sbom_sha256": hashlib.sha256(blob).hexdigest(),
        }
    report_raw = json.dumps(
        {"schema_version": 2, "status": "PASS", "release_source_sha256": sha}
    ).encode()
    report_path = dataset / "security-scan.json"
    report_path.write_bytes(report_raw)
    report_sha = hashlib.sha256(report_raw).hexdigest()
    candidate_path = dataset / "candidate.json"
    candidate_raw = json.dumps({"release_source_sha256": sha, "runtime": claims}).encode()
    candidate_path.write_bytes(candidate_raw)
    candidate_sha = hashlib.sha256(candidate_raw).hexdigest()
    runtime = {
        family: {key: row[key] for key in ("sbom_sha256", "local_id", "descriptor_digest")}
        for family, row in claims.items()
    }
    binding = {"report_sha256": report_sha, "release_source_sha256": sha, "runtime": runtime}
    for gate in manifest:
        if not gate["mandatory"]:
            continue
        key = gate["id"]
        node = (
            module._ANDROID_TEST
            if key == "P12-T07"
            else "tests/p13/test_release_evidence.py::synthetic_seal_probe"
        )
        if key == "P13-T01":
            node = module._SCAN_TEST
        if key == "P13-T06":
            node = module._IMAGE_TEST
        if key == "P06-T01":
            node = module._SANDBOX_TEST
        result = {
            "id": key,
            "mandatory": True,
            "requirements": gate["requirements"],
            "status": "PASS",
            "collected": 1,
            "executed": 1,
            "passed": 1,
            "failed": 0,
            "skipped": 0,
            "pytest_exit": 0,
            "runner": "regression",
            "selection": "P13",
            "command": ["python", "tests"],
            "timestamp_utc": at,
            "platform": "SYNTHETIC_PARSER_INPUT_ONLY",
            "python": "3.12.13",
            "fake_adapters": True,
            "protected_writes": False,
            "learner_l0": False,
            "source_commit": "c" * 40,
            "source_tree_clean": True,
            "test_nodeids": [node],
            "release_source_sha256": sha,
            "release_source_unchanged": True,
            "release_candidate_sha256": candidate_sha,
            "release_scan_snapshot_sha256": report_sha,
            "release_run_id": "a" * 32,
            "observations": [
                {"test": node, "values": {"real_android_sdk": 37, "verified_external_effects": 0}}
            ],
        }
        if key == "P13-T01":
            result["observations"] = [
                {"test": node, "values": {"security_scan_attestation": binding}}
            ]
        if key == "P13-T06":
            result["observations"] = [
                {"test": node, "values": {"actual_local_runtime_images": claims}}
            ]
        if key == "P06-T01":
            result["observations"] = [
                {
                    "test": node,
                    "values": {
                        "fixture_image_sha256": claims["sandbox"]["local_id"].removeprefix(
                            "sha256:"
                        )
                    },
                }
            ]
        (dataset / (key + ".json")).write_text(json.dumps(result))
    accepted = module.verify(dataset, "P13")
    assert accepted["deploy_authorized"] is False
    assert accepted["security_scan_attestation_sha256"] == report_sha
    assert accepted["candidate_sha256"] == candidate_sha
    assert accepted["release_run_id"] == "a" * 32
    assert accepted["source_commit"] == "c" * 40
    assert accepted["runtime_inventory_sha256"] == {
        family: row["sbom_sha256"] for family, row in claims.items()
    }
    _check_detached_fixture_cli(dataset, accepted, module, monkeypatch, capsys)
    scan_gate = dataset / "P13-T01.json"
    scan_record = scan_gate.read_text()
    scan_result = json.loads(scan_record)
    observation = scan_result["observations"][0]
    for observations in ([], [observation, observation], [{**observation, "test": "other"}]):
        scan_gate.write_text(json.dumps({**scan_result, "observations": observations}))
        with pytest.raises(ValueError, match="observation missing or ambiguous"):
            module.verify(dataset, "P13")
    for tested in (
        {family: row for family, row in runtime.items() if family != "learner"},
        {**runtime, "edge": {**runtime["edge"], "sbom_sha256": "e" * 64}},
        {**runtime, "foundation": {**runtime["foundation"], "local_id": "sha256:" + "e" * 64}},
        {**runtime, "learner": {**runtime["learner"], "descriptor_digest": "sha256:" + "e" * 64}},
    ):
        scan_gate.write_text(
            json.dumps(
                {
                    **scan_result,
                    "observations": [
                        {
                            **observation,
                            "values": {"security_scan_attestation": {**binding, "runtime": tested}},
                        }
                    ],
                }
            )
        )
        with pytest.raises(
            ValueError, match="P13-T01 scanned runtime does not match exact P13-T06"
        ):
            module.verify(dataset, "P13")
    scan_gate.write_text(scan_record)
    sandbox_gate = dataset / "P06-T01.json"
    sandbox_original = sandbox_gate.read_text()
    sandbox_result = json.loads(sandbox_original)
    sandbox_result["observations"][0]["values"]["fixture_image_sha256"] = "d" * 64
    sandbox_gate.write_text(json.dumps(sandbox_result))
    with pytest.raises(ValueError, match="sandbox physically tested"):
        module.verify(dataset, "P13")
    sandbox_gate.write_text(sandbox_original)
    report_path.write_bytes(report_raw + b" ")
    with pytest.raises(ValueError, match="release input or collection mismatch"):
        module.verify(dataset, "P13")
    report_path.write_bytes(report_raw)
    selected = dataset / "P13-T11.json"
    original = selected.read_text()
    selected.unlink()
    with pytest.raises(ValueError, match="inventory incomplete"):
        module.verify(dataset, "P13")
    for change in (
        {"status": "BLOCKED", "skipped": 1},
        {"collected": True},
        {"release_source_sha256": "0" * 64},
        {"release_source_unchanged": False},
        {"release_candidate_sha256": None},
        {"release_scan_snapshot_sha256": "0" * 64},
        {"release_run_id": "b" * 32},
        {"timestamp_utc": "different-run"},
        {"test_nodeids": ["synthetic-only"]},
        {"pytest_exit": 1},
        {"source_commit": "d" * 40},
        {"source_commit": None},
        {"source_tree_clean": False},
        {"learner_l0": True},
    ):
        selected.write_text(json.dumps({**json.loads(original), **change}))
        with pytest.raises(ValueError):
            module.verify(dataset, "P13")
    selected.write_text(original)
    monkeypatch.setattr(module, "read_pinned", lambda: {"P13-T11": ["tests/p13/pinned_but_absent"]})
    with pytest.raises(ValueError, match="release input or collection mismatch: P13-T11"):
        module.verify(dataset, "P13")
    monkeypatch.setattr(module, "read_pinned", lambda: {})
    android = dataset / "P12-T07.json"
    android_before = android.read_text()
    values = {"real_android_sdk": 37, "verified_external_effects": 0}
    for observations in (
        [],
        [{"test": module._ANDROID_TEST + "_unrecognized", "values": values}],
        [
            {
                "test": module._ANDROID_TEST,
                "values": {**values, "verified_external_effects": False},
            }
        ],
    ):
        android.write_text(json.dumps({**json.loads(android_before), "observations": observations}))
        with pytest.raises(ValueError, match="actual Android acceptance missing"):
            module.verify(dataset, "P13")
    android.write_text(android_before)
    with (inventories / "learner.cdx.json").open("ab") as broken:
        broken.write(b" ")
    with pytest.raises(ValueError, match="inventory and accepted gate evidence disagree"):
        module.verify(dataset, "P13")
    record_property("negative_seal_cases", 29)


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
def test_release_prep_inputs_copy_exact_report_and_refuse_changed_or_reused_bundle(
    tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    module = importlib.import_module("run_gates")
    for key, value in {
        "BUDDY_NATIVE_ADB_SERIAL": "emulator-fixture-synthetic",
        "DOCKER_HOST": "unix:///tmp/buddy-synthetic.sock",
        "DOCKER_CONTEXT": "",
        "BUDDY_P13_CANDIDATE_JSON": "",
        "BUDDY_P13_SECURITY_REPORT": "",
        "BUDDY_P13_SBOM_DIR": "",
    }.items():
        monkeypatch.setenv(key, value)
    sboms = tmp_path / "inventories"
    sboms.mkdir()
    claims = {}
    for family in (*module.RELEASE_FAMILIES, *module.SUPPORT_FAMILIES):
        payload = family.encode()
        (sboms / f"{family}.cdx.json").write_bytes(payload)
        claims[family] = {
            "local_id": "sha256:" + "c" * 64,
            "descriptor_digest": "sha256:" + "d" * 64,
            "sbom_sha256": hashlib.sha256(payload).hexdigest(),
        }
    source = "a" * 64
    (tmp_path / "candidate.json").write_text(
        json.dumps(
            {
                "release_source_sha256": source,
                "runtime": {name: claims[name] for name in module.RELEASE_FAMILIES},
                "supporting": {name: claims[name] for name in module.SUPPORT_FAMILIES},
            }
        )
    )
    scan = tmp_path / "independent-scan.json"
    now = datetime.now(UTC).isoformat()
    report = {
        "schema_version": 2,
        "status": "PASS",
        "release_source_sha256": source,
        "scanner": {"db_updated_at": now},
        "checked_at": now,
        **{
            section: {
                family: {
                    "local_image_id": claims[family]["local_id"],
                    "oci_descriptor_digest": claims[family]["descriptor_digest"],
                    "sbom_sha256": claims[family]["sbom_sha256"],
                }
                for family in families
            }
            for section, families in (
                ("runtime", module.RELEASE_FAMILIES),
                ("supporting_images", module.SUPPORT_FAMILIES),
            )
        },
    }
    frozen = tmp_path / "security-scan.json"
    for variation, message in (
        ({"schema_version": 1}, "archived scans"),
        ({"status": "BLOCKED"}, "has not passed"),
        ({"runtime": {"edge": report["runtime"]["edge"]}}, "every prepared image"),
        ({"supporting_images": {}}, "every supporting image"),
        (
            {
                "supporting_images": {
                    **report["supporting_images"],
                    "database": {
                        **report["supporting_images"]["database"],
                        "local_image_id": "sha256:" + "e" * 64,
                    },
                }
            },
            "different database image",
        ),
        ({"release_source_sha256": "9" * 64}, "different source"),
        ({"scanner": {"db_updated_at": "2000-01-01T00:00:00+00:00"}}, "is stale"),
    ):
        scan.write_text(json.dumps({**report, **variation}))
        with pytest.raises(ValueError, match=message):
            module.release_inputs(tmp_path, scan, source)
        assert not frozen.exists()
    report["runtime"]["sandbox"]["local_image_id"] = "sha256:" + "e" * 64
    scan.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="different sandbox image"):
        module.release_inputs(tmp_path, scan, source)
    assert not frozen.exists()
    report["runtime"]["sandbox"]["local_image_id"] = claims["sandbox"]["local_id"]
    scan.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="current source"):
        module.release_inputs(tmp_path, scan, "b" * 64)
    (sboms / "sandbox.cdx.json").write_bytes(b"changed")
    with pytest.raises(ValueError, match="inventory changed: sandbox"):
        module.release_inputs(tmp_path, scan, source)
    (sboms / "sandbox.cdx.json").write_bytes(b"sandbox")
    with monkeypatch.context() as bad_context:
        bad_context.setenv("DOCKER_CONTEXT", "different-context")
        with pytest.raises(ValueError, match="isolated local"):
            module.release_inputs(tmp_path, scan, source)
    module.release_inputs(tmp_path, scan, source)
    original = scan.read_bytes()
    scan.write_bytes(b"{}")
    assert frozen.read_bytes() == original
    with pytest.raises(FileExistsError):
        module.release_inputs(tmp_path, scan, source)
    (tmp_path / "P00-T01.json").write_text("{}")
    with pytest.raises(ValueError, match="reuse earlier"):
        module.release_inputs(tmp_path, scan, source)


@pytest.mark.gate("P13-T06")
@pytest.mark.unit
def test_diagnostic_cli_cannot_overwrite_prepared_bundle_or_follow_gate_symlink(tmp_path):
    output = tmp_path / "results"
    output.mkdir()
    source = tmp_path / "test_fixture.py"
    source.write_text("import pytest\n@pytest.mark.gate('P00-T02')\ndef test_selected(): pass\n")
    command = [
        sys.executable,
        "scripts/run_gates.py",
        "gate",
        "P00-T02",
        "--tests",
        str(source),
        "--output-dir",
        str(output),
    ]
    candidate = output / "candidate.json"
    candidate.write_text("untouched synthetic candidate")
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert result.returncode == 2 and "separate from release evidence" in result.stderr
    gate = output / "P00-T02.json"
    assert not gate.exists()
    candidate.unlink()
    original = tmp_path / "unrelated.json"
    original.write_text("untouched unrelated file")
    gate.symlink_to(original)
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and not gate.is_symlink()
    assert json.loads(gate.read_bytes())["status"] == "PASS"
    assert original.read_text() == "untouched unrelated file"


@pytest.mark.gate("P13-T12")
@pytest.mark.unit
def test_gate_records_real_switches_and_release_needs_clean_commit(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    module = importlib.import_module("run_gates")
    assert module.runtime_flags({}) == {
        "fake_adapters": True,
        "protected_writes": False,
        "learner_l0": False,
    }
    flags = module.runtime_flags({"BUDDY_FAKE_ADAPTERS": "false", "BUDDY_LEARNER_L0": "1"})
    assert flags == {"fake_adapters": False, "protected_writes": False, "learner_l0": True}
    with pytest.raises(ValueError, match="BUDDY_PROTECTED_WRITES"):
        module.runtime_flags({"BUDDY_PROTECTED_WRITES": "maybe"})
    commit, _ = module.source_commit()
    assert commit is None or len(commit) == 40
    monkeypatch.setattr(module, "source_sha256", lambda _root=ROOT: "1" * 64)
    monkeypatch.setattr(module, "release_inputs", lambda *_: pytest.fail("not reached"))
    report = tmp_path / "scan.json"
    report.write_text("{}")
    for state in ((None, False), ("c" * 40, False)):
        monkeypatch.setattr(module, "source_commit", lambda _root=ROOT, state=state: state)
        argv = ["regression", "P13", "--output-dir", str(tmp_path), "--release-report", str(report)]
        assert module.main(argv) == 2
    assert not any(tmp_path.glob("P??-T??.json"))


@pytest.mark.gate("P13-T12")
@pytest.mark.contract
def test_pinned_gate_tests_are_current_and_a_missing_one_blocks(tmp_path, monkeypatch):
    check = subprocess.run(
        [sys.executable, "scripts/run_gates.py", "pin", "all", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert check.returncode == 0, check.stderr
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    module = importlib.import_module("run_gates")
    gate = {"id": "P00-T02", "phase": "P00", "mandatory": True, "requirements": []}
    results = module.GateResults({"P00-T02"}, [gate])
    results.items["P00-T02"] = {"tests/a.py::one"}
    fields = {"when": "call", "passed": True, "skipped": False, "failed": False}
    report = type("Report", (), {**fields, "user_properties": []})
    results.reports["tests/a.py::one"] = [report()]
    pinned = {"P00-T02": ["tests/a.py::one", "tests/a.py::two"]}
    summary = results.summarize(gate, 0, pinned)
    assert summary["status"] == "BLOCKED"
    assert summary["missing_pinned_tests"] == ["tests/a.py::two"]
    assert results.summarize(gate, 0, {"P00-T02": ["tests/a.py::one"]})["status"] == "PASS"
    assert results.summarize(gate, 0, {})["status"] == "BLOCKED"


@pytest.mark.gate("P13-T06")
@pytest.mark.security
def test_p13_t06_signed_fixture_has_no_release_authority():
    private = Ed25519PrivateKey.generate()
    review = {
        "scope": "synthetic_local_review_only",
        "subject": "test release acceptance policy",
        "deploy_authorized": False,
        "real_external_effects_authorized": False,
        "owner_release_signoff": "PENDING_SEPARATE_OWNER_DECISION",
    }
    checked = json.dumps(review, sort_keys=True).encode()
    signature = private.sign(checked)
    private.public_key().verify(signature, checked)
    for forbidden in ("deploy_authorized", "real_external_effects_authorized"):
        with pytest.raises(InvalidSignature):
            private.public_key().verify(
                signature, json.dumps({**review, forbidden: True}, sort_keys=True).encode()
            )
    assert review["owner_release_signoff"] == "PENDING_SEPARATE_OWNER_DECISION"
