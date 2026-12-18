"""Immutable aggregate models, checked activation, and conservative as-of reads."""

import argparse
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Any, TypedDict

import psycopg
from psycopg.pq import TransactionStatus

from child_ai.engine.rank import RankPolicy
from child_ai.settings import database_parameters, require_learner_l0, required_secret
from child_ai.statistics import Statistic, read_statistics
from common.experience import MAX_SEQ, canonical, digest
from common.strict_json import decode_json

MAX_WATERMARKS = 100
MAX_MANIFEST = 8 * 1024 * 1024
ALG = "beta_binomial_v1"
SCHEMA = 1
CATALOG = 1
_CONFIG = {
    "prior_alpha": 1,
    "prior_beta": 1,
    "credible_mass_percent": 95,
    "catalog": CATALOG,
    "rank_policy": asdict(RankPolicy()),
}
_ROW_FIELDS = tuple(Statistic.__dataclass_fields__)
_SCHEMA_HASH = digest(
    {"manifest_schema": SCHEMA, "watermark_fields": ["stream_id", "seq"], "row_fields": _ROW_FIELDS}
)
_STREAM = re.compile(r"stream_[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"beta_v1_[0-9a-f]{64}")


class Watermark(TypedDict):
    stream_id: str
    seq: int


@dataclass(frozen=True, slots=True)
class Snapshot:
    learner_version: str
    available_at: datetime
    data_as_of: datetime
    watermarks: tuple[Watermark, ...]
    rows: tuple[Statistic, ...]
    strategy_catalog_version: int
    data_sha256: str
    state_sha256: str
    config_sha256: str
    code_sha256: str
    schema_sha256: str

    @property
    def version(self) -> str:
        return self.learner_version


@lru_cache(maxsize=1)
def _code_hash() -> str:
    root = Path(__file__).resolve().parents[1]
    names = (
        "child_ai/engine/beta.py",
        "child_ai/engine/rank.py",
        "child_ai/snapshots.py",
        "child_ai/statistics.py",
        "child_ai/store.py",
        "common/advice.py",
        "common/experience.py",
    )
    return digest([[name, sha256((root / name).read_bytes()).hexdigest()] for name in names])


def model_compatibility() -> dict[str, str | int]:
    """Exact current installed model/schema versions, no candidate-supplied values."""
    return {
        "code_sha256": _code_hash(),
        "config_sha256": digest(_CONFIG),
        "schema_sha256": _SCHEMA_HASH,
        "strategy_catalog_version": CATALOG,
    }


def _invalid() -> ValueError:
    return ValueError("SNAPSHOT_INVALID")


def _idle(conn: psycopg.Connection[Any]) -> None:
    require_learner_l0()
    if not conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("SNAPSHOT_REQUIRES_DEDICATED_CONNECTION")


def _sha(value: object) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _int_in(value: object, min_value: int, max_value: int) -> bool:
    return type(value) is int and min_value <= value <= max_value


def _row(raw: object) -> Statistic:
    if not isinstance(raw, dict) or set(raw) != set(_ROW_FIELDS):
        raise _invalid()
    row = Statistic(**raw)
    if (
        not isinstance(row.stream_id, str)
        or not _STREAM.fullmatch(row.stream_id)
        or row.task_type
        not in ("repository_review", "backend_optimization", "regression_test", "patch_preparation")
        or row.complexity not in ("low", "medium", "high")
        or row.environment not in ("synthetic", "authorized_pilot")
        or row.strategy_id not in ("inspect_first", "test_first", "baseline_first")
        or not all(
            _int_in(v, 1, 100)
            for v in (
                row.agent_major_version,
                row.selector_version,
                row.verification_rule_version,
                row.strategy_version,
            )
        )
        or not _int_in(row.trials, 0, MAX_SEQ)
        or not _int_in(row.successes, 0, row.trials)
        or not _int_in(row.excluded, 0, MAX_SEQ)
        or row.trials + row.excluded == 0
    ):
        raise _invalid()
    return row


def _verify(manifest: str, checksum: str) -> tuple[dict[str, Any], tuple[Statistic, ...]]:
    raw = manifest.encode("utf-8")
    if len(raw) > MAX_MANIFEST or sha256(raw).hexdigest() != checksum:
        raise _invalid()
    obj = decode_json(raw)
    if (
        not isinstance(obj, dict)
        or set(obj)
        != {
            "schema",
            "algorithm",
            "strategy_catalog_version",
            "code_sha256",
            "config_sha256",
            "schema_sha256",
            "data_sha256",
            "state_sha256",
            "watermarks",
            "statistics",
        }
        or canonical(obj) != raw
        or not _int_in(obj["schema"], SCHEMA, SCHEMA)
        or obj["algorithm"] != ALG
        or not _int_in(obj["strategy_catalog_version"], CATALOG, CATALOG)
        or obj["code_sha256"] != _code_hash()
        or obj["config_sha256"] != digest(_CONFIG)
        or obj["schema_sha256"] != _SCHEMA_HASH
        or not _sha(obj["data_sha256"])
        or not _sha(obj["state_sha256"])
        or not isinstance(obj["watermarks"], list)
        or not 1 <= len(obj["watermarks"]) <= MAX_WATERMARKS
        or not isinstance(obj["statistics"], list)
    ):
        raise _invalid()
    marks: dict[str, int] = {}
    previous = ""
    for item in obj["watermarks"]:
        if (
            not isinstance(item, dict)
            or set(item) != {"stream_id", "seq"}
            or not isinstance(item["stream_id"], str)
            or not _STREAM.fullmatch(item["stream_id"])
            or item["stream_id"] <= previous
            or not _int_in(item["seq"], 0, MAX_SEQ)
        ):
            raise _invalid()
        previous = item["stream_id"]
        marks[previous] = item["seq"]
    rows = tuple(_row(item) for item in obj["statistics"])
    previous_key: tuple[Any, ...] | None = None
    totals = dict.fromkeys(marks, 0)
    for row in rows:
        key = tuple(getattr(row, name) for name in _ROW_FIELDS[:-3])
        if row.stream_id not in marks or (previous_key is not None and key <= previous_key):
            raise _invalid()
        previous_key = key
        totals[row.stream_id] += row.trials + row.excluded
        if totals[row.stream_id] > marks[row.stream_id]:
            raise _invalid()
    if obj["state_sha256"] != digest([obj["watermarks"], obj["statistics"]]):
        raise _invalid()
    return obj, rows


def _capture(conn: psycopg.Connection[Any], streams: Sequence[str]) -> tuple[str, str, datetime]:
    # The caller establishes a consistent repeatable-read transaction before
    # taking this conservative data cutoff at a database-clock read.
    if (
        not 1 <= len(streams) <= MAX_WATERMARKS
        or isinstance(streams, str)
        or any(not isinstance(s, str) or not _STREAM.fullmatch(s) for s in streams)
        or len(set(streams)) != len(streams)
    ):
        raise ValueError("INVALID_SNAPSHOT_SCOPE")
    at = conn.execute("SELECT clock_timestamp()").fetchone()
    assert at is not None
    ids = sorted(streams)
    cursors = conn.execute(
        """
        SELECT stream_id,through_seq FROM learner.cursors WHERE stream_id=ANY(%s::text[])
        ORDER BY stream_id COLLATE "C"
        """,
        (ids,),
    ).fetchall()
    if [s for s, _ in cursors] != ids:
        raise ValueError("UNKNOWN_SNAPSHOT_STREAM")
    watermarks = [{"stream_id": stream, "seq": seq} for stream, seq in cursors]
    state = [asdict(row) for row in read_statistics(conn, ids)]
    input_hash = sha256(b"buddy-learner-data-v1\n")
    input_hash.update(canonical(watermarks) + b"\n")
    expected = dict(cursors)
    seen = dict.fromkeys(expected, 0)
    # Stream receipt preimages instead of fetching the entire history at once.
    with conn.cursor(name="snapshot_input_receipts") as cursor:
        cursor.execute(
            """
            SELECT stream_id,seq,event_id,digest,kind FROM learner.receipts
            WHERE stream_id=ANY(%s::text[]) ORDER BY stream_id COLLATE "C",seq
            """,
            (ids,),
        )
        for receipt in cursor:
            stream, seq, *_ = receipt
            if seq != seen[stream] + 1:
                raise _invalid()
            seen[stream] = seq
            input_hash.update(canonical(receipt) + b"\n")
    if seen != expected:
        raise _invalid()
    manifest = canonical(
        {
            "schema": SCHEMA,
            "algorithm": ALG,
            "strategy_catalog_version": CATALOG,
            "code_sha256": _code_hash(),
            "config_sha256": digest(_CONFIG),
            "schema_sha256": _SCHEMA_HASH,
            "data_sha256": input_hash.hexdigest(),
            "state_sha256": digest([watermarks, state]),
            "watermarks": watermarks,
            "statistics": state,
        }
    )
    checksum = sha256(manifest).hexdigest()
    return manifest.decode("utf-8"), checksum, at[0]


def snapshot_generation(conn: psycopg.Connection[Any]) -> int:
    row = conn.execute("SELECT generation FROM learner.snapshot_pointer WHERE slot").fetchone()
    if row is None:
        raise _invalid()
    return int(row[0])


def load_active(conn: psycopg.Connection[Any], *, as_of: datetime | None = None) -> Snapshot | None:
    _idle(conn)
    if as_of is not None and as_of.utcoffset() is None:
        raise ValueError("INVALID_SNAPSHOT_CUTOFF")
    row = conn.execute("SELECT * FROM learner.read_snapshot()").fetchone()
    if row is None:
        return None
    version, manifest, checksum, data_as_of, available_at = row
    if (
        version != "beta_v1_" + checksum
        or available_at < data_as_of
        or (as_of is not None and max(available_at, data_as_of) > as_of)
    ):
        return None
    try:
        obj, rows = _verify(manifest, checksum)
    except (ValueError, RecursionError):
        return None  # No incompatible/corrupt snapshot can provide advice.
    return Snapshot(
        version,
        available_at,
        data_as_of,
        tuple(obj["watermarks"]),
        rows,
        CATALOG,
        obj["data_sha256"],
        obj["state_sha256"],
        obj["config_sha256"],
        obj["code_sha256"],
        obj["schema_sha256"],
    )


def _activate(conn: psycopg.Connection[Any], version: str, expected_generation: int) -> int:
    if not _int_in(expected_generation, 0, MAX_SEQ) or not _VERSION.fullmatch(version):
        raise ValueError("INVALID_SNAPSHOT_ACTIVATION")
    row = conn.execute(
        "SELECT learner.activate_snapshot(%s,%s)", (version, expected_generation)
    ).fetchone()
    if row is None:
        raise _invalid()
    return int(row[0])


def observe_activation(conn: psycopg.Connection[Any], version: str, generation: int) -> Snapshot:
    """Record a verified post-commit visibility receipt, never a precommit timestamp."""
    _idle(conn)
    row = conn.execute("SELECT learner.observe_snapshot(%s,%s)", (version, generation)).fetchone()
    if row != (True,):
        raise ValueError("SNAPSHOT_ACTIVATION_NOT_VISIBLE")
    observed = load_active(conn)
    if observed is None or observed.learner_version != version:
        raise ValueError("SNAPSHOT_NOT_SAFE_TO_SERVE")
    return observed


def _persist_snapshot(conn: psycopg.Connection[Any], streams: Sequence[str]) -> str:
    manifest, checksum, data_as_of = _capture(conn, streams)
    _verify(manifest, checksum)
    version = "beta_v1_" + checksum
    conn.execute(
        """
        INSERT INTO learner.snapshot_versions(learner_version,manifest,manifest_digest,data_as_of)
        VALUES (%s,%s,%s,%s) ON CONFLICT (learner_version) DO NOTHING
        """,
        (version, manifest, checksum, data_as_of),
    )
    return version


def stage_snapshot(conn: psycopg.Connection[Any], streams: Sequence[str]) -> str:
    """Stage the exact aggregate without touching the activation pointer."""
    _idle(conn)
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        return _persist_snapshot(conn, streams)


def staged_model(
    conn: psycopg.Connection[Any], version: str
) -> tuple[dict[str, Any], tuple[Statistic, ...]]:
    """Read checked staged metadata and counts; this is not a release receipt."""
    row = conn.execute(
        "SELECT manifest,manifest_digest FROM learner.snapshot_versions WHERE learner_version=%s",
        (version,),
    ).fetchone()
    if row is None or version != "beta_v1_" + row[1]:
        raise _invalid()
    return _verify(row[0], row[1])


def publish_snapshot(
    conn: psycopg.Connection[Any], streams: Sequence[str], *, expected_generation: int
) -> Snapshot:
    """Build exact current stats for approved streams and atomically switch the pointer."""
    _idle(conn)
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        version = _persist_snapshot(conn, streams)
        generation = _activate(conn, version, expected_generation)
    return observe_activation(conn, version, generation)


def rollback_snapshot(
    conn: psycopg.Connection[Any], version: str, *, expected_generation: int
) -> Snapshot:
    """Move to an intact previous version only if its data has no superseding review."""
    _idle(conn)
    with conn.transaction():
        staged_model(conn, version)
        generation = _activate(conn, version, expected_generation)
    return observe_activation(conn, version, generation)


def main() -> None:
    require_learner_l0()
    parser = argparse.ArgumentParser(description="Stage an isolated local model for offline review")
    parser.add_argument("--expected-generation", type=int)
    parser.add_argument("--stage", action="store_true")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--stream", action="append")
    scope.add_argument("--rollback")
    args = parser.parse_args()
    if args.stage and (args.rollback or args.expected_generation is not None):
        parser.error("--stage takes approved streams only")
    if not args.stage and args.expected_generation is None:
        parser.error("use --stage or provide the legacy expected generation")
    with psycopg.connect(
        **database_parameters(),
        user="child_snapshot_writer",
        password=required_secret("CHILD_SNAPSHOT_DB_PASSWORD"),
        autocommit=True,
    ) as conn:
        if args.stage:
            print(stage_snapshot(conn, args.stream))
            return
        if args.rollback:
            snapshot = rollback_snapshot(
                conn, args.rollback, expected_generation=args.expected_generation
            )
        else:
            snapshot = publish_snapshot(
                conn, args.stream, expected_generation=args.expected_generation
            )
        print(f"{snapshot.learner_version} generation {snapshot_generation(conn)}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, psycopg.Error):
        raise SystemExit("learner snapshot operation failed") from None
