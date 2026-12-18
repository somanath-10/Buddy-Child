from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

type Channel = Literal["webhook", "email", "messaging", "issue"]
type InboxStatus = Literal["NEW", "SUMMARIZED", "DISMISSED"]
SourceKey = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,99}$")]
Revision = Annotated[int, Field(ge=1, le=10000)]
MAX_BODY_BYTES = 256 * 1024


class AttachmentMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    media_type: Annotated[str, Field(pattern=r"^[a-zA-Z0-9.+-]{1,63}/[a-zA-Z0-9.+-]{1,63}$")]
    size_bytes: Annotated[int, Field(ge=0, le=10 * 1024 * 1024)]


class InboundEnvelope(BaseModel):
    """Verified adapter output. Its contents have no decision authority."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal[2] = 2
    provider_id: SourceKey
    channel: Channel
    source_account_id: SourceKey
    external_event_id: SourceKey
    project_id: UUID
    received_at: AwareDatetime
    body_ref: UUID
    body_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    attachment_metadata_refs: Annotated[tuple[UUID, ...], Field(max_length=10)]
    trust: Literal["untrusted_data"] = "untrusted_data"


class ReviewCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    decision: Literal["review", "dismiss", "accept"]
    expected_version: Annotated[int, Field(ge=1, le=10000)]


class InboxItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    project_id: UUID
    provider: str
    channel: Channel
    status: InboxStatus
    version: int
    source_revision: int
    received_at: AwareDatetime
    retain_until: AwareDatetime
    attachment_count: int
    trust: Literal["untrusted_data"] = "untrusted_data"


class InboxPage(BaseModel):
    items: list[InboxItem]
    next_cursor: UUID | None


class InboundReceipt(BaseModel):
    inbox_id: UUID
    status: Literal["inbox_only"] = "inbox_only"


class ReviewReceipt(BaseModel):
    inbox_id: UUID
    decision: Literal["review", "dismiss"]
    status: InboxStatus
    version: int
