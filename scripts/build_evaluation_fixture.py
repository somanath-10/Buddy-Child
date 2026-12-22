"""Generate and verify reproducible, group-separated P11 fixtures (never operational data)."""

import argparse
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from random import Random
from typing import Any

from child_ai.evaluation.dataset import freeze_dataset, parse_dataset, verify_successor

SEED = 20261217
START = datetime(2026, 1, 1, 12, tzinfo=UTC)
TASKS = (
    ("repository_review", "low", "inspect_first", 0.86),
    ("regression_test", "medium", "test_first", 0.64),
    ("backend_optimization", "high", "baseline_first", 0.78),
)


def _id(kind: str, index: int = 0) -> str:
    return kind + "_" + sha256(f"buddy-p11:{SEED}:{kind}:{index}".encode()).hexdigest()[:32]


def _time(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def fixture_manifest(stream_id: str | None = None) -> dict[str, Any]:
    rng = Random(SEED)
    decisions: list[dict[str, Any]] = []
    verdicts: list[dict[str, Any]] = []
    for i in range(240):
        task, complexity, strategy, rate = TASKS[i % len(TASKS)]
        at = START + timedelta(minutes=i)
        observation = _id("observation", i)
        decisions.append(
            {
                "observation_id": observation,
                "group_id": _id("group", i // 2),
                "decision_at": _time(at),
                "decision_watermark": len(verdicts),
                "task_type": task,
                "complexity": complexity,
                "environment": "synthetic",
                "agent_major_version": 2,
                "strategy_catalog_version": 1,
                "selector_version": 1,
                "verification_rule_version": 2,
                "strategy_id": strategy,
                "strategy_version": 1,
                "latency_ms": 25 + rng.randrange(45),
                "cost_microunits": 10 + rng.randrange(6),
            }
        )
        if i % 53 == 0:
            continue
        passed = rng.random() < rate
        diagnostic = i % 43 == 0
        verdicts.append(
            {
                "observation_id": observation,
                "revision": 0,
                "seq": len(verdicts) + 1,
                "committed_at": _time(at + timedelta(seconds=3)),
                "label": "unknown" if diagnostic else ("success" if passed else "failure"),
                "verification_rule_version": 2,
                "test_passed": None if diagnostic else passed,
                "criteria_passed": None if diagnostic else True,
                "security_passed": None if diagnostic else True,
            }
        )
    return {
        "schema_version": 1,
        "dataset_id": _id("dataset"),
        "dataset_revision": 1,
        "parent_manifest_sha256": None,
        "seed": SEED,
        "provenance": "deterministic_synthetic_fixture",
        "scope": "offline_synthetic_L0",
        "stream_id": stream_id or _id("stream"),
        "train_before": _time(START + timedelta(minutes=90)),
        "validation_before": _time(START + timedelta(minutes=150)),
        "frozen_at": _time(START + timedelta(minutes=240)),
        "rows": decisions,
        "verdicts": verdicts,
    }


def write_fixtures(output: Path, stream_id: str | None = None) -> None:
    fixture = fixture_manifest(stream_id)
    parent_data, parent_hash = freeze_dataset(fixture)
    parent = parse_dataset(parent_data, expected_sha256=parent_hash)
    corrected = next(row for row in reversed(fixture["verdicts"]) if row["label"] == "success")
    successor_fixture = {
        **fixture,
        "dataset_revision": 2,
        "parent_manifest_sha256": parent_hash,
        "frozen_at": _time(START + timedelta(minutes=242)),
        "verdicts": [
            *fixture["verdicts"],
            {
                **corrected,
                "revision": 1,
                "seq": len(fixture["verdicts"]) + 1,
                "committed_at": _time(START + timedelta(minutes=241)),
                "label": "failure",
                "test_passed": False,
            },
        ],
    }
    latest_data, latest_hash = freeze_dataset(successor_fixture)
    verify_successor(parent, parse_dataset(latest_data, expected_sha256=latest_hash))
    output.mkdir(parents=True, exist_ok=True)
    for version, payload, digest in ((1, parent_data, parent_hash), (2, latest_data, latest_hash)):
        target = output / f"synthetic-v{version}.json"
        target.write_bytes(payload)
        target.with_suffix(".sha256").write_text(digest + "\n", encoding="ascii")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--stream-id", help="opaque stream_<32 hex> (default: the frozen fixture)")
    args = parser.parse_args()
    # freeze_dataset rejects any malformed identifier before a file is written.
    write_fixtures(args.output_dir, args.stream_id)


if __name__ == "__main__":
    main()
