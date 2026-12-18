from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from buddy.inbox.contracts import MAX_BODY_BYTES, AttachmentMetadata, Channel, Revision, SourceKey
from common.strict_json import decode_json
from integrations.ingress.signing import IngressRejected, verify_fixture


class FixtureMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source_account_id: SourceKey
    external_event_id: SourceKey
    revision: Revision = 1
    content: Annotated[str, Field(max_length=16384)]
    sender_display: Annotated[str, Field(max_length=200)] | None = None
    attachments: Annotated[list[AttachmentMetadata], Field(max_length=10)] = Field(
        default_factory=list
    )

    @field_validator("content", "sender_display")
    @classmethod
    def valid_text(cls, value: str | None) -> str | None:
        if value is not None:
            if "\x00" in value:
                raise ValueError("NUL is unsupported")
            value.encode("utf-8")
        return value


@dataclass(frozen=True, slots=True)
class VerifiedDelivery:
    provider: str
    channel: Channel
    project_key: str
    message: FixtureMessage


class IngressAdapter(Protocol):
    def accept(
        self,
        *,
        source: str,
        timestamp: str,
        signature: str,
        raw: bytes,
        now: datetime,
    ) -> VerifiedDelivery: ...


class SignedFixtureIngress:
    def __init__(
        self,
        key: str,
        provider: str,
        channel: Channel,
        model: type[FixtureMessage],
    ) -> None:
        self._key, self._provider, self._channel, self._model = key, provider, channel, model

    def accept(
        self,
        *,
        source: str,
        timestamp: str,
        signature: str,
        raw: bytes,
        now: datetime,
    ) -> VerifiedDelivery:
        if len(raw) > MAX_BODY_BYTES:
            raise IngressRejected(413, "BODY_TOO_LARGE")
        project_key = verify_fixture(
            self._key, self._provider, source, timestamp, raw, signature, now
        )
        try:
            message = self._model.model_validate(decode_json(raw))
        except (ValueError, ValidationError, RecursionError) as error:
            raise IngressRejected(422, "INVALID_ENVELOPE") from error
        if message.source_account_id != source:
            raise IngressRejected(403, "SOURCE_MISMATCH")
        return VerifiedDelivery(self._provider, self._channel, project_key, message)
