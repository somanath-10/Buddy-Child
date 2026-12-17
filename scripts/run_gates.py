"""Select checkpoint tests and write sanitized outcomes without pytest log bodies."""

import argparse
import json
import platform
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]


class Gate(TypedDict):
    id: str
    phase: str
    mandatory: bool
    requirements: list[str]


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

    def summarize(self, gate: Gate, exit_code: int) -> dict[str, object]:
        ids = sorted(self.items[gate["id"]])
        reports = [report for node in ids for report in self.reports[node]]
        calls = [report for report in reports if report.when == "call"]
        passed = sum(report.passed and not hasattr(report, "wasxfail") for report in calls)
        skipped = sum(report.skipped or hasattr(report, "wasxfail") for report in reports)
        failed = sum(report.failed for report in reports)
        if not ids:
            status = "NOT RUN"
        elif failed:
            status = "FAIL"
        elif passed < len(ids) or skipped or exit_code not in (0, 1):
            status = "BLOCKED"
        else:
            status = "PASS"
        return {
            "id": gate["id"],
            "status": status,
            "mandatory": gate["mandatory"],
            "requirements": gate["requirements"],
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("gate", "phase", "regression"))
    parser.add_argument("value")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "evidence" / ".run")
    parser.add_argument("--tests", type=Path, default=ROOT / "tests")
    args = parser.parse_args(argv)
    try:
        gates = read_manifest()
        selected = select(gates, args.mode, args.value)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2

    plugin = GateResults(set(gates), selected)
    pytest_args = ["-q", "-ra", "--tb=short", "-c", str(ROOT / "pyproject.toml"), str(args.tests)]
    pytest_exit = int(pytest.main(pytest_args, plugins=[plugin]))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    run_context = {
        "runner": args.mode,
        "selection": args.value,
        "command": [Path(sys.executable).name, "-m", "pytest", *pytest_args[:-1], args.tests.name],
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "platform": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(),
        "fake_adapters": True,
        "protected_writes": False,
        "learner_l0": False,
        "test_seed": "fixed inputs; disposable database and correlation IDs are generated",
        "pytest_exit": pytest_exit,
    }
    # Store relative paths so published evidence does not contain host paths.
    run_context["command"] = [
        str(part).replace(str(ROOT) + "/", "") for part in run_context["command"]
    ]
    results = [plugin.summarize(gate, pytest_exit) for gate in selected]
    for result in results:
        path = args.output_dir / f"{result['id']}.json"
        path.write_text(json.dumps({**run_context, **result}, indent=2) + "\n")
        print(
            f"{result['id']} {result['status']} ({result['passed']}/{result['collected']} passed)"
        )
    return int(pytest_exit != 0 or any(result["status"] != "PASS" for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
