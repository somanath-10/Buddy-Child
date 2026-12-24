"""Select checkpoint tests and write sanitized outcomes without pytest log bodies."""

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from collections import defaultdict
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TypedDict
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
RELEASE_FAMILIES = ("edge", "foundation", "learner", "sandbox")
SUPPORT_FAMILIES = ("database", "temporal")  # patched locally from official pinned images
PINNED_TESTS = ROOT / "traceability" / "gate-tests.json"
MAX_SCAN_BYTES = 4 * 1024 * 1024


class Gate(TypedDict):
    id: str
    phase: str
    mandatory: bool
    requirements: list[str]


_RELEASE_INPUTS = (
    "src",
    "tests",
    "migrations",
    "infrastructure",
    "apps",
    ".github",
    "traceability",
    "contracts",
    "scripts",
    "docs/architecture",
    "docs/phases",
    "evaluations",
    "configs",
    "pyproject.toml",
    "uv.lock",
    "alembic.ini",
    "Makefile",
    ".python-version",
    ".dockerignore",
    ".gitignore",
)


def source_sha256(root: Path = ROOT) -> str:
    names = subprocess.check_output(
        [
            "git",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            *_RELEASE_INPUTS,
        ],
        cwd=root,
        timeout=15,
    ).split(b"\0")
    digest = hashlib.sha256()
    for name in sorted(set(names) - {b""}):
        path = root / name.decode()
        if path.is_symlink():
            raise ValueError("release input may not be a symlink")
        if not path.is_file():
            raise ValueError("release input missing")
        digest.update(name + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    if not any(names):
        raise ValueError("no release inputs")
    return digest.hexdigest()


def source_commit(root: Path = ROOT) -> tuple[str | None, bool]:
    """Return HEAD and whether every release input matches it exactly."""
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=root, timeout=15, text=True
        ).strip()
        changes = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=all", "--", *_RELEASE_INPUTS],
            cwd=root,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None, False
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        return None, False
    return commit, not changes


def runtime_flags(environ: dict[str, str] | None = None) -> dict[str, bool]:
    """Record the capability switches the gateway reads, not assumed defaults."""
    env = os.environ if environ is None else environ
    defaults = {"fake_adapters": True, "protected_writes": False, "learner_l0": False}
    flags = {}
    for name, default in defaults.items():
        raw = env.get(f"BUDDY_{name.upper()}")
        if raw is None:
            flags[name] = default
        elif raw.strip().lower() in {"1", "true", "yes", "on"}:
            flags[name] = True
        elif raw.strip().lower() in {"0", "false", "no", "off"}:
            flags[name] = False
        else:
            raise ValueError(f"BUDDY_{name.upper()} is not a boolean")
    return flags


def require_local_engine() -> None:
    if not re.fullmatch(r"unix:///[^\s]+", os.getenv("DOCKER_HOST", "")) or os.getenv(
        "DOCKER_CONTEXT"
    ):
        raise ValueError("set DOCKER_HOST to the isolated local fixture Unix socket only")


def _scan_matches_candidate(
    raw: bytes,
    source: str,
    images: dict[str, dict[str, object]],
    support: dict[str, dict[str, object]],
) -> None:
    report = json.loads(raw)
    if (
        not isinstance(report, dict)
        or type(report.get("schema_version")) is not int
        or (report["schema_version"] != 2)
    ):
        raise ValueError(
            "a new version 2 security report is required; archived scans are evidence only"
        )
    if report.get("status") != "PASS":
        raise ValueError("independent security review has not passed")
    if report.get("release_source_sha256") != source:
        raise ValueError("security report is for different source")
    runtime = report["runtime"]
    if not isinstance(runtime, dict) or set(runtime) != set(images):
        raise ValueError("security report does not scan every prepared image")
    supporting = report.get("supporting_images")
    if not isinstance(supporting, dict) or set(supporting) != set(support):
        raise ValueError("security report does not scan every supporting image")
    for family, image in {**images, **support}.items():
        row = {**runtime, **supporting}[family]
        if not isinstance(row, dict) or any(
            row.get(field) != image[claim]
            for field, claim in (
                ("local_image_id", "local_id"),
                ("oci_descriptor_digest", "descriptor_digest"),
                ("sbom_sha256", "sbom_sha256"),
            )
        ):
            raise ValueError(f"security report is for a different {family} image")
    updated = datetime.fromisoformat(report["scanner"]["db_updated_at"])
    checked = datetime.fromisoformat(report["checked_at"])
    now = datetime.now(UTC)
    if not (
        updated.utcoffset() is not None
        and checked.utcoffset() is not None
        and now - timedelta(hours=48) <= updated <= checked <= now + timedelta(minutes=2)
    ):
        raise ValueError("security report or advisory database is stale")


def release_inputs(output: Path, source_report: Path, source: str) -> tuple[str, str]:
    require_local_engine()
    if not os.getenv("BUDDY_NATIVE_ADB_SERIAL"):
        raise ValueError("a named disposable Android emulator is required")
    candidate = output / "candidate.json"
    expected_report = output / "security-scan.json"
    if (
        output.is_symlink()
        or candidate.is_symlink()
        or not candidate.is_file()
        or candidate.stat().st_size > 8192
        or (output / "inventories").is_symlink()
    ):
        raise ValueError("invalid local candidate preparation")
    candidate_raw = candidate.read_bytes()
    record = json.loads(candidate_raw)
    if (
        record["release_source_sha256"] != source
        or set(record["runtime"]) != set(RELEASE_FAMILIES)
        or set(record.get("supporting", {})) != set(SUPPORT_FAMILIES)
    ):
        raise ValueError("candidate does not match current source and runtime families")
    for family, image in {**record["runtime"], **record["supporting"]}.items():
        path = output / "inventories" / f"{family}.cdx.json"
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size > MAX_SCAN_BYTES
            or hashlib.sha256(path.read_bytes()).hexdigest() != image["sbom_sha256"]
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", image["local_id"])
        ):
            raise ValueError(f"prepared runtime inventory changed: {family}")
    if any(output.glob("P??-T??.json")) or (output / "release-evidence.json").exists():
        raise ValueError("release output must not reuse earlier gate results")
    if expected_report.is_symlink() or expected_report.exists():
        raise FileExistsError("release output already has a security report snapshot")
    if source_report.is_symlink() or not source_report.is_file():
        raise ValueError("security report must be a regular file, not a symlink")
    with source_report.open("rb") as incoming:
        raw = incoming.read(MAX_SCAN_BYTES + 1)
    if not raw or len(raw) > MAX_SCAN_BYTES:
        raise ValueError("missing or oversized security report")
    _scan_matches_candidate(raw, source, record["runtime"], record["supporting"])
    with expected_report.open("xb") as frozen:
        frozen.write(raw)
    os.environ["BUDDY_P13_SECURITY_REPORT"] = str(expected_report.absolute())
    os.environ["BUDDY_P13_SBOM_DIR"] = str((output / "inventories").absolute())
    os.environ["BUDDY_P13_CANDIDATE_JSON"] = str(candidate.absolute())
    return hashlib.sha256(candidate_raw).hexdigest(), hashlib.sha256(raw).hexdigest()


def _write_record(path: Path, payload: str, *, release: bool) -> None:
    if release:
        with path.open("x", encoding="utf-8") as target:
            target.write(payload)
        return
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix=".gate-", dir=path.parent, delete=False
    ) as target:
        temporary = Path(target.name)
        try:
            target.write(payload)
            target.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def read_manifest() -> dict[str, Gate]:
    directory = ROOT / "traceability"
    schema = json.loads((directory / "gates.schema.json").read_text())
    manifest = json.loads((directory / "gates.json").read_text())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(manifest)
    gates: dict[str, Gate] = {}
    for gate in manifest["gates"]:
        gate_id = gate["id"]
        if gate_id in gates or gate["phase"] != gate_id.split("-")[0]:
            raise ValueError(f"duplicate checkpoint or inconsistent phase for {gate_id}")
        gates[gate_id] = gate
    return gates


def select(gates: dict[str, Gate], mode: str, value: str) -> list[Gate]:
    if mode == "gate":
        if value not in gates:
            raise ValueError(f"unknown checkpoint {value}")
        return [gates[value]]
    phases = {gate["phase"] for gate in gates.values()}
    if value not in phases:
        raise ValueError(f"unknown phase {value}")
    selected = [
        gate
        for gate in gates.values()
        if gate["mandatory"]
        and (gate["phase"] == value if mode == "phase" else gate["phase"] <= value)
    ]
    if not selected:
        raise ValueError(f"no mandatory checkpoints selected for {value}")
    return selected


class GateResults:
    def __init__(self, known: set[str], selected: list[Gate]) -> None:
        self.known = known
        self.selected = {gate["id"] for gate in selected}
        self.items: dict[str, set[str]] = defaultdict(set)
        self.reports: dict[str, list[pytest.TestReport]] = defaultdict(list)

    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item]
    ) -> None:
        kept, discarded = [], []
        for item in items:
            identifiers = set()
            for mark in item.iter_markers("gate"):
                if len(mark.args) != 1 or mark.kwargs or mark.args[0] not in self.known:
                    raise pytest.UsageError(f"invalid checkpoint mark on {item.nodeid}")
                identifiers.add(mark.args[0])
            matches = identifiers & self.selected
            if matches:
                kept.append(item)
                for gate_id in matches:
                    self.items[gate_id].add(item.nodeid)
            else:
                discarded.append(item)
        config.hook.pytest_deselected(items=discarded)
        items[:] = kept

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self.reports[report.nodeid].append(report)

    def summarize(
        self, gate: Gate, exit_code: int, pinned: dict[str, list[str]] | None = None
    ) -> dict[str, object]:
        ids = sorted(self.items[gate["id"]])
        # A gate must run every test pinned for it, not merely any one marked test.
        missing = [] if pinned is None else sorted(set(pinned.get(gate["id"], [])) - set(ids))
        unpinned = pinned is not None and not pinned.get(gate["id"])
        reports = [report for node in ids for report in self.reports[node]]
        calls = [report for report in reports if report.when == "call"]
        passed = sum(report.passed and not hasattr(report, "wasxfail") for report in calls)
        skipped = sum(report.skipped or hasattr(report, "wasxfail") for report in reports)
        failed = sum(report.failed for report in reports)
        if not ids:
            status = "NOT RUN"
        elif failed:
            status = "FAIL"
        elif passed < len(ids) or skipped or exit_code not in (0, 1) or missing or unpinned:
            status = "BLOCKED"
        else:
            status = "PASS"
        return {
            "id": gate["id"],
            "status": status,
            "mandatory": gate["mandatory"],
            "requirements": gate["requirements"],
            "test_nodeids": ids,
            **({"missing_pinned_tests": missing} if pinned is not None else {}),
            "collected": len(ids),
            "executed": len(calls),
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "observations": [
                {"test": report.nodeid, "values": dict(report.user_properties)}
                for report in calls
                if report.passed and report.user_properties
            ],
        }


def read_pinned(path: Path = PINNED_TESTS) -> dict[str, list[str]]:
    document = json.loads(path.read_text())
    pinned = document.get("gates") if document.get("version") == 1 else None
    if not isinstance(pinned, dict) or not all(
        isinstance(nodes, list) and nodes == sorted(set(nodes)) and nodes
        for nodes in pinned.values()
    ):
        raise ValueError("invalid pinned gate test list")
    return pinned


def pin(gates: dict[str, Gate], tests: Path, *, check: bool) -> int:
    """Write (or check) the exact tests each checkpoint must run."""
    plugin = GateResults(set(gates), list(gates.values()))
    args = ["-q", "--collect-only", "-p", "no:cacheprovider", "-c", str(ROOT / "pyproject.toml")]
    with open(os.devnull, "w") as quiet, redirect_stdout(quiet):
        collected = int(pytest.main([*args, str(tests)], plugins=[plugin]))
    if collected != 0:
        print("Collection failed; nothing pinned.", file=sys.stderr)
        return 2
    current = {gate: sorted(nodes) for gate, nodes in sorted(plugin.items.items()) if nodes}
    payload = json.dumps({"version": 1, "gates": current}, indent=1, sort_keys=True) + "\n"
    if check:
        stale = PINNED_TESTS.read_text() != payload
        if stale:
            print(
                "traceability/gate-tests.json is stale; run: make pin-gate-tests", file=sys.stderr
            )
        return int(stale)
    PINNED_TESTS.write_text(payload)
    print(f"Pinned {sum(map(len, current.values()))} tests for {len(current)} checkpoints")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("gate", "phase", "regression", "pin"))
    parser.add_argument("value")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "evidence" / ".run")
    parser.add_argument("--tests", type=Path, default=ROOT / "tests")
    parser.add_argument("--release-report", type=Path)
    parser.add_argument("--check", action="store_true", help="with pin: fail if stale")
    args = parser.parse_args(argv)
    if args.mode == "pin":
        if args.value != "all" or args.tests.resolve() != ROOT / "tests":
            parser.error("pin takes 'all' and the repository test directory")
        return pin(read_manifest(), args.tests, check=args.check)
    try:
        gates = read_manifest()
        selected = select(gates, args.mode, args.value)
        repository_tests = args.tests.resolve() == ROOT / "tests"
        pinned = read_pinned() if repository_tests else None
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2

    full_release = (
        args.mode == "regression" and args.value == "P13" and args.tests.resolve() == ROOT / "tests"
    )
    release_run_id = None
    bound_candidate = bound_report = None
    try:
        if args.output_dir.is_symlink():
            raise ValueError("gate output directory cannot be a symlink")
        start_digest = source_sha256() if full_release else None
        commit, clean = source_commit()
        flags = runtime_flags()
        if args.release_report:
            if not full_release or start_digest is None:
                raise ValueError("--release-report requires the complete P13 regression")
            if commit is None or not clean:
                raise ValueError("release evidence needs a committed, unmodified source tree")
            bound_candidate, bound_report = release_inputs(
                args.output_dir, args.release_report, start_digest
            )
            release_run_id = uuid4().hex
            os.environ.pop("PYTEST_ADDOPTS", None)
            os.environ.pop("PYTEST_PLUGINS", None)
            os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        else:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            if any(
                (args.output_dir / filename).exists()
                for filename in ("candidate.json", "security-scan.json", "release-evidence.json")
            ):
                raise ValueError(
                    "diagnostics need an output directory separate from release evidence"
                )
            os.environ.pop("BUDDY_P13_CANDIDATE_JSON", None)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        print(f"Gate inputs refused: {error}", file=sys.stderr)
        return 2
    plugin = GateResults(set(gates), selected)
    pytest_args = ["-q", "-ra", "--tb=short", "-c", str(ROOT / "pyproject.toml"), str(args.tests)]
    pytest_exit = int(pytest.main(pytest_args, plugins=[plugin]))
    try:
        same_source = not full_release or (
            start_digest == source_sha256()
            and (not args.release_report or source_commit() == (commit, True))
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        same_source = False
    run_context = {
        "runner": args.mode,
        "selection": args.value,
        "command": [Path(sys.executable).name, "-m", "pytest", *pytest_args[:-1], args.tests.name],
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "platform": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(),
        **flags,
        "test_seed": "fixed inputs; disposable database and correlation IDs are generated",
        "pytest_exit": pytest_exit,
        "source_commit": commit,
        "source_tree_clean": clean,
        "release_source_sha256": start_digest,
        "release_source_unchanged": same_source if full_release else None,
        "release_candidate_sha256": bound_candidate,
        "release_scan_snapshot_sha256": bound_report,
        "release_run_id": release_run_id,
    }
    # Store relative paths so published evidence does not contain host paths.
    run_context["command"] = [
        str(part).replace(str(ROOT) + "/", "") for part in run_context["command"]
    ]
    results = [plugin.summarize(gate, pytest_exit, pinned) for gate in selected]
    for result in results:
        if not same_source and result["status"] == "PASS":
            result["status"] = "BLOCKED"
        path = args.output_dir / f"{result['id']}.json"
        try:
            _write_record(
                path,
                json.dumps({**run_context, **result}, indent=2) + "\n",
                release=release_run_id is not None,
            )
        except OSError as error:
            print(f"Gate evidence not written: {error}", file=sys.stderr)
            return 2
        print(
            f"{result['id']} {result['status']} ({result['passed']}/{result['collected']} passed)"
        )
    return int(
        not same_source or pytest_exit != 0 or any(result["status"] != "PASS" for result in results)
    )


if __name__ == "__main__":
    raise SystemExit(main())
