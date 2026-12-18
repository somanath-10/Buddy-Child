"""Data-only P09 experience wire contract shared by Buddy and child-ai."""

from datetime import datetime
from hashlib import sha256
from json import dumps
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

MAX_SEQ = (1 << 53) - 1
MAX_EVENTS = 100
type _Seq = Annotated[int, Field(ge=1, le=MAX_SEQ)]
type _Cursor = Annotated[int, Field(ge=0, le=MAX_SEQ)]
type _Version = Annotated[int, Field(ge=1, le=100)]
type _Stream = Annotated[str, Field(pattern=r"^stream_[0-9a-f]{32}$")]
type _EventId = Annotated[str, Field(pattern=r"^event_[0-9a-f]{32}$")]
type _OutcomeId = Annotated[str, Field(pattern=r"^outcome_[0-9a-f]{32}$")]
type _Consumer = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")]
type _Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type _Label = Literal["success", "failure", "unknown", "denied", "cancelled", "excluded"]


def canonical(obj: object) -> bytes:
    return dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def digest(obj: object) -> str:
    return sha256(canonical(obj)).hexdigest()


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class _V2(_Wire):
    schema_version: Annotated[int, Field(ge=2, le=2)]
    stream_id: _Stream


class _Event(_V2):
    event_id: _EventId
    seq: _Seq
    occurred_at: Annotated[
        str,
        Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$"),
    ]
    outcome_opaque_id: _OutcomeId

    @field_validator("occurred_at")
    @classmethod
    def calendar_time(cls, value: str) -> str:
        datetime.fromisoformat(value)
        return value


class _Verdict(_Event):
    verification_rule_version: _Version
    label: _Label
    test_passed: bool | None
    criteria_passed: bool | None
    security_passed: bool | None

    @model_validator(mode="after")
    def coherent_label(self) -> Self:
        flags = (self.test_passed, self.criteria_passed, self.security_passed)
        if (self.label == "success" and not all(flag is True for flag in flags)) or (
            self.label == "failure" and not any(flag is False for flag in flags)
        ):
            raise ValueError("label predicates mismatch")
        return self


class _Verified(_Verdict):
    event_type: Literal["verified_outcome"]
    task_type: Literal[
        "repository_review", "backend_optimization", "regression_test", "patch_preparation"
    ]
    strategy_id: Literal["inspect_first", "test_first", "baseline_first"]
    strategy_version: _Version
    agent_major_version: _Version
    selector_version: _Version
    complexity: Literal["low", "medium", "high"]
    environment: Literal["synthetic", "authorized_pilot"]
    duration_ms: Annotated[int, Field(ge=0, le=86_400_000)]


class _Correction(_Verdict):
    event_type: Literal["correction"]
    original_event_id: _EventId
    correction_revision: Annotated[int, Field(ge=1, le=10000)]
    reason: Literal["verified_regression", "owner_feedback", "label_error"]


class _Tombstone(_Event):
    event_type: Literal["tombstone"]
    original_event_id: _EventId
    correction_revision: Annotated[int, Field(ge=1, le=10000)]
    reason: Literal["retention", "authorized_deletion"]


type _EventType = Annotated[_Verified | _Correction | _Tombstone, Field(discriminator="event_type")]

_EVENT = TypeAdapter[_EventType](_EventType)


class _Entry(_Wire):
    seq: _Seq
    event: _EventType
    digest: _Digest

    @model_validator(mode="after")
    def check_integrity(self) -> Self:
        if self.seq != self.event.seq or self.digest != digest(self.event.model_dump()):
            raise ValueError("event integrity mismatch")
        return self


class _Page(_V2):
    after_seq: _Cursor
    events: Annotated[list[Any], Field(max_length=MAX_EVENTS)]
    high_watermark: _Cursor
    next_after_seq: _Cursor
    has_more: bool

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        if not self.after_seq <= self.next_after_seq <= self.high_watermark or self.has_more != (
            self.next_after_seq < self.high_watermark
        ):
            raise ValueError("cursor mismatch")
        return self


class _Pull(_V2):
    after_seq: _Cursor
    limit: Annotated[int, Field(ge=1, le=MAX_EVENTS)]


class _Ack(_V2):
    consumer_id: _Consumer
    through_seq: _Seq
    last_event_id: _EventId
    last_event_digest: _Digest


def _checked(model: type[_Wire], obj: object) -> dict[str, Any]:
    try:
        return model.model_validate(obj).model_dump()
    except ValidationError:
        raise ValueError("EXPERIENCE_CONTRACT_INVALID") from None


def validate_event(obj: object) -> dict[str, Any]:
    try:
        event = _EVENT.validate_python(obj).model_dump()
    except ValidationError:
        raise ValueError("EXPERIENCE_CONTRACT_INVALID") from None
    if event.get("original_event_id") == event["event_id"]:
        raise ValueError("EXPERIENCE_CONTRACT_INVALID")
    return event


def validate_entry(obj: object) -> dict[str, Any]:
    entry = _checked(_Entry, obj)
    if entry["event"].get("original_event_id") == entry["event"]["event_id"]:
        raise ValueError("EXPERIENCE_CONTRACT_INVALID")
    return entry


def validate_page_shape(obj: object) -> dict[str, Any]:
    """Validate only bounds and metadata so a consumer can process valid prefixes."""
    return _checked(_Page, obj)


def validate_page(obj: object) -> dict[str, Any]:
    page = validate_page_shape(obj)
    cursor = page["after_seq"]
    entries = []
    for item in page["events"]:
        entry = validate_entry(item)
        cursor += 1
        if entry["seq"] != cursor or entry["event"]["stream_id"] != page["stream_id"]:
            raise ValueError("EXPERIENCE_CONTRACT_INVALID")
        entries.append(entry)
    if cursor != page["next_after_seq"]:
        raise ValueError("EXPERIENCE_CONTRACT_INVALID")
    return {**page, "events": entries}


def validate_pull(obj: object) -> dict[str, Any]:
    return _checked(_Pull, obj)


def validate_ack(obj: object) -> dict[str, Any]:
    return _checked(_Ack, obj)
