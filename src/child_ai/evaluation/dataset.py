"""Frozen synthetic datasets, exact learner provenance, and grouped chronological splits."""

from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from re import fullmatch
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from common.advice import Complexity, StrategyId, TaskType
from common.advice_auth import utc_time
from common.experience import MAX_SEQ, canonical
from common.strict_json import decode_json

MAX_DATASET_BYTES = 8 * 1024 * 1024
_MAX_ROWS = 10000
_MAX_VERDICTS = 20000

type _Clock = Annotated[
    str,
    Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$"),
]
type _Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type _Observation = Annotated[str, Field(pattern=r"^observation_[0-9a-f]{32}$")]
type _Version = Annotated[int, Field(ge=1, le=100)]
type _Cursor = Annotated[int, Field(ge=0, le=MAX_SEQ)]
type Label = Literal[
    "success", "failure", "unknown", "denied", "cancelled", "excluded", "tombstone"
]


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class _Decision(_Wire):
    observation_id: _Observation
    group_id: Annotated[str, Field(pattern=r"^group_[0-9a-f]{32}$")]
    decision_at: _Clock
    decision_watermark: _Cursor
    task_type: TaskType
    complexity: Complexity
    environment: Literal["synthetic"]
    agent_major_version: _Version
    strategy_catalog_version: _Version
    selector_version: _Version
    verification_rule_version: _Version
    strategy_id: StrategyId
    strategy_version: _Version
    latency_ms: Annotated[int, Field(ge=0, le=86_400_000)]
    cost_microunits: Annotated[int, Field(ge=0, le=1_000_000_000)]
    snapshot_available_at: _Clock | None = None
    snapshot_data_as_of: _Clock | None = None
    snapshot_watermark: _Cursor | None = None


class _Verdict(_Wire):
    observation_id: _Observation
    revision: Annotated[int, Field(ge=0, le=10000)]
    seq: Annotated[int, Field(ge=1, le=MAX_SEQ)]
    committed_at: _Clock
    label: Label
    verification_rule_version: _Version
    test_passed: bool | None
    criteria_passed: bool | None
    security_passed: bool | None


class _Manifest(_Wire):
    schema_version: Annotated[int, Field(ge=1, le=1)]
    dataset_id: Annotated[str, Field(pattern=r"^dataset_[0-9a-f]{32}$")]
    dataset_revision: Annotated[int, Field(ge=1, le=10000)]
    parent_manifest_sha256: _Digest | None
    seed: Annotated[int, Field(ge=0, le=(1 << 32) - 1)]
    provenance: Literal["deterministic_synthetic_fixture"]
    scope: Literal["offline_synthetic_L0"]
    stream_id: Annotated[str, Field(pattern=r"^stream_[0-9a-f]{32}$")]
    train_before: _Clock
    validation_before: _Clock
    frozen_at: _Clock
    rows: Annotated[list[_Decision], Field(min_length=3, max_length=_MAX_ROWS)]
    verdicts: Annotated[list[_Verdict], Field(max_length=_MAX_VERDICTS)]


@dataclass(frozen=True, slots=True)
class Row:
    observation_id: str
    group_id: str
    decision_at: datetime
    decision_watermark: int
    task_type: TaskType
    complexity: Complexity
    environment: Literal["synthetic"]
    agent_major_version: int
    strategy_catalog_version: int
    selector_version: int
    verification_rule_version: int
    strategy_id: StrategyId
    strategy_version: int
    latency_ms: int
    cost_microunits: int
    snapshot_available_at: datetime | None
    snapshot_data_as_of: datetime | None
    snapshot_watermark: int | None


@dataclass(frozen=True, slots=True)
class Verdict:
    observation_id: str
    revision: int
    seq: int
    committed_at: datetime
    label: Label
    verification_rule_version: int
    test_passed: bool | None
    criteria_passed: bool | None
    security_passed: bool | None


@dataclass(frozen=True, slots=True)
class Dataset:
    dataset_id: str
    dataset_revision: int
    parent_manifest_sha256: str | None
    manifest_sha256: str
    seed: int
    stream_id: str
    train_before: datetime
    validation_before: datetime
    frozen_at: datetime
    train: tuple[Row, ...]
    validation: tuple[Row, ...]
    holdout: tuple[Row, ...]
    timeline: tuple[Verdict, ...]
    _rows_by_id: Mapping[str, Row]
    _votes_by_id: Mapping[str, tuple[Verdict, ...]]

    @property
    def rows(self) -> tuple[Row, ...]:
        return self.train + self.validation + self.holdout

    def verdicts(self, row: Row) -> tuple[Verdict, ...]:
        if self._rows_by_id.get(row.observation_id) != row:
            raise ValueError("DATASET_ROW_OUT_OF_SCOPE")
        return self._votes_by_id.get(row.observation_id, ())

    def label_as_of(
        self, row: Row, cutoff: datetime, *, watermark: int | None = None
    ) -> Verdict | None:
        """Use only authoritative commits strictly before this UTC instant."""
        if cutoff.utcoffset() != timedelta(0) or (
            watermark is not None and (type(watermark) is not int or not 0 <= watermark <= MAX_SEQ)
        ):
            raise ValueError("INVALID_DATASET_CUTOFF")
        return next(
            (
                vote
                for vote in reversed(self.verdicts(row))
                if vote.committed_at < cutoff and (watermark is None or vote.seq <= watermark)
            ),
            None,
        )

    def final_label(self, row: Row) -> Verdict | None:
        history = self.verdicts(row)
        return history[-1] if history else None


def _invalid() -> ValueError:
    return ValueError("DATASET_INVALID")


def _clock(raw: str) -> datetime:
    return datetime.fromisoformat(raw)


def _optional_clock(raw: str | None) -> datetime | None:
    return _clock(raw) if raw is not None else None


def _wire(obj: object) -> _Manifest:
    try:
        return _Manifest.model_validate(obj)
    except (ValidationError, RecursionError):
        raise _invalid() from None


def _canonical(manifest: _Manifest) -> bytes:
    # Normalize equivalent UTC representations before sealing.
    projection = manifest.model_dump()
    for key in ("train_before", "validation_before", "frozen_at"):
        projection[key] = utc_time(_clock(projection[key]))
    for row in projection["rows"]:
        for key in ("decision_at", "snapshot_available_at", "snapshot_data_as_of"):
            if row[key] is not None:
                row[key] = utc_time(_clock(row[key]))
    for vote in projection["verdicts"]:
        vote["committed_at"] = utc_time(_clock(vote["committed_at"]))
    sealed = canonical(projection)
    if len(sealed) > MAX_DATASET_BYTES:
        raise _invalid()
    return sealed


def _materialize(manifest: _Manifest, checksum: str) -> Dataset:
    train, validation, frozen = map(
        _clock, (manifest.train_before, manifest.validation_before, manifest.frozen_at)
    )
    if not train < validation < frozen or (manifest.dataset_revision == 1) != (
        manifest.parent_manifest_sha256 is None
    ):
        raise _invalid()
    groups: dict[str, int] = {}
    rows: dict[str, Row] = {}
    splits: tuple[list[Row], list[Row], list[Row]] = ([], [], [])
    previous: tuple[datetime, str] | None = None
    for value in manifest.rows:
        when = _clock(value.decision_at)
        available = _optional_clock(value.snapshot_available_at)
        data_as_of = _optional_clock(value.snapshot_data_as_of)
        marks = (available, data_as_of, value.snapshot_watermark)
        key = when, value.observation_id
        if (
            when >= frozen
            or value.observation_id in rows
            or (previous is not None and previous >= key)
            or 0 < sum(mark is None for mark in marks) < len(marks)
            or (
                data_as_of is not None
                and available is not None
                and not data_as_of <= available <= frozen
            )
        ):
            raise _invalid()
        previous = key
        split = 0 if when < train else 1 if when < validation else 2
        if groups.setdefault(value.group_id, split) != split:
            raise ValueError("DATASET_GROUP_CROSSES_SPLITS")
        row = Row(
            **{
                **value.model_dump(),
                "decision_at": when,
                "snapshot_available_at": available,
                "snapshot_data_as_of": data_as_of,
            }
        )
        rows[value.observation_id] = row
        splits[split].append(row)
    if not all(splits):
        raise _invalid()

    revisions: dict[str, list[Verdict]] = {}
    timeline: list[Verdict] = []
    for seq, typed_vote in enumerate(manifest.verdicts, 1):
        row_ = rows.get(typed_vote.observation_id)
        when = _clock(typed_vote.committed_at)
        if (
            row_ is None
            or typed_vote.seq != seq
            or not row_.decision_at < when <= frozen
            or (timeline and when < timeline[-1].committed_at)
        ):
            raise _invalid()
        history = revisions.setdefault(typed_vote.observation_id, [])
        flags = (typed_vote.test_passed, typed_vote.criteria_passed, typed_vote.security_passed)
        if (
            typed_vote.revision != len(history)
            or (
                not history
                and (
                    typed_vote.label == "tombstone"
                    or typed_vote.verification_rule_version != row_.verification_rule_version
                )
            )
            or (history and history[-1].label == "tombstone")
            or (typed_vote.label == "success" and not all(flag is True for flag in flags))
            or (typed_vote.label == "failure" and not any(flag is False for flag in flags))
            or (typed_vote.label == "tombstone" and any(flag is not None for flag in flags))
        ):
            raise _invalid()
        vote = Verdict(**{**typed_vote.model_dump(), "committed_at": when})
        history.append(vote)
        timeline.append(vote)

    committed = [v.committed_at for v in timeline]
    for current in rows.values():
        if current.decision_watermark > bisect_left(committed, current.decision_at):
            raise ValueError("DATASET_FUTURE_DECISION_WATERMARK")
        if current.snapshot_watermark is not None and current.snapshot_watermark > len(timeline):
            raise _invalid()
    return Dataset(
        manifest.dataset_id,
        manifest.dataset_revision,
        manifest.parent_manifest_sha256,
        checksum,
        manifest.seed,
        manifest.stream_id,
        train,
        validation,
        frozen,
        tuple(splits[0]),
        tuple(splits[1]),
        tuple(splits[2]),
        tuple(timeline),
        MappingProxyType(rows),
        MappingProxyType({key: tuple(history) for key, history in revisions.items()}),
    )


def freeze_dataset(obj: object) -> tuple[bytes, str]:
    """Seal a checked synthetic fixture before evaluating; no input references survive."""
    manifest = _wire(obj)
    raw = _canonical(manifest)
    checksum = sha256(raw).hexdigest()
    _materialize(manifest, checksum)
    return raw, checksum


def parse_dataset(payload: bytes, *, expected_sha256: str) -> Dataset:
    """Require independently specified exact manifest bytes."""
    if (
        len(payload) > MAX_DATASET_BYTES
        or not fullmatch(r"[0-9a-f]{64}", expected_sha256)
        or sha256(payload).hexdigest() != expected_sha256
    ):
        raise ValueError("DATASET_DIGEST_MISMATCH")
    try:
        obj = decode_json(payload)
    except (ValueError, RecursionError):
        raise _invalid() from None
    manifest = _wire(obj)
    if payload != _canonical(manifest):
        raise ValueError("DATASET_NOT_CANONICAL")
    return _materialize(manifest, expected_sha256)


def load_dataset(path: Path, *, expected_sha256: str) -> Dataset:
    with path.open("rb") as source:
        return parse_dataset(source.read(MAX_DATASET_BYTES + 1), expected_sha256=expected_sha256)


def verify_successor(prior: Dataset, successor: Dataset) -> None:
    """A revision may append labels/reviews but may not rewrite decisions, cuts, or events."""
    old_count = len(prior.timeline)
    if (
        successor.parent_manifest_sha256 != prior.manifest_sha256
        or successor.dataset_revision != prior.dataset_revision + 1
        or (successor.dataset_id, successor.seed, successor.stream_id)
        != (prior.dataset_id, prior.seed, prior.stream_id)
        or (successor.train_before, successor.validation_before)
        != (prior.train_before, prior.validation_before)
        or successor.frozen_at <= prior.frozen_at
        or successor.rows != prior.rows
        or successor.timeline[:old_count] != prior.timeline
        or len(successor.timeline) <= old_count
        or successor.timeline[old_count].committed_at <= prior.frozen_at
    ):
        raise ValueError("DATASET_REVISION_LINEAGE_MISMATCH")
