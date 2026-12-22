import re
import unicodedata
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, Field, StringConstraints, field_validator, model_validator

from buddy.conversation.schemas import StrictDTO

# Defense in depth for known credential fields/shapes, not a general DLP guarantee.
# Neither this text nor the search query is eligible for model or telemetry export.
_CREDENTIAL = re.compile(
    r"""(?ix)
    (?:\b|_)(?:api[ _-]?key|password|passwd|secret|(?:access|auth|refresh|session|private|client|api)
    [ _-]?(?:key|secret|token)|token|authorization|cookie|credential)\b["']?\s*[:=]
    |\bbearer\s+\S+|\b(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-)[a-z0-9_-]{6,}
    |\b(?:akia|asia)[a-z0-9]{16}\b|\beyJ[\w-]+\.[\w-]+\.[\w-]+
    |-----BEGIN [A-Z ]*PRIVATE KEY-----|\b[a-z]{2,16}://[^/\s]+:[^/\s]+@
    """
)


# A topic names what the content is, so a credential name there marks the content itself.
_CREDENTIAL_TOPIC = re.compile(
    r"(?:^|[_.-])(?:api[_-]?key|password|passwd|secret|(?:access|auth|refresh|session|private"
    r"|client|api)[_-]?(?:key|secret|token)|token|authorization|cookie|credential)$"
)
# Joiners are part of emoji sequences and of Persian and Indic spelling.
_JOINERS = str.maketrans("", "", "\u200c\u200d")


def safe_text(value: str) -> str:
    # Drop joiners before the checks, so that they cannot split a credential name.
    normalized = unicodedata.normalize("NFKC", value).translate(_JOINERS)
    if (
        not normalized.strip()
        or any(unicodedata.category(c).startswith("C") and c not in "\n\t\r" for c in normalized)
        or _CREDENTIAL.search(normalized)
    ):
        raise ValueError("Text not eligible for memory")
    return value


def safe_topic(value: str) -> str:
    if _CREDENTIAL_TOPIC.search(value):
        raise ValueError("Topic not eligible for memory")
    return safe_text(value)


Topic = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,63}$"), AfterValidator(safe_topic)
]
Content = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=2048),
    AfterValidator(safe_text),
]
Sensitivity = Literal["private", "internal"]
Version = Annotated[int, Field(ge=1, le=1_000_000)]
Lifetime = Annotated[int, Field(ge=1, le=31_536_000)]


class FactBody(StrictDTO):
    content: Content
    sensitivity: Sensitivity = "private"
    expires_in_seconds: Lifetime = 2_592_000
    retain_for_seconds: Lifetime | None = None

    @model_validator(mode="after")
    def retention(self) -> Self:
        if (
            self.retain_for_seconds is not None
            and self.retain_for_seconds < self.expires_in_seconds
        ):
            raise ValueError("Retention cannot precede expiry")
        return self


class Evidence(FactBody):
    topic: Topic
    kind: Literal["fact", "document"] = "fact"


class Instruction(FactBody):
    topic: Topic
    confirm_instruction: Literal[True]

    @field_validator("confirm_instruction", mode="before")
    @classmethod
    def explicit_confirmation(cls, value: object) -> bool:
        if value is not True:
            raise ValueError("Explicit confirmation required")
        return True


class Correction(FactBody):
    expected_version: Version
    confirm_instruction: bool = False


class Fact(StrictDTO):
    id: UUID
    actor_id: UUID
    project_id: UUID
    version: Version
    kind: Literal["instruction", "fact", "document"]
    topic: Topic
    content: Content
    source_ref: UUID
    trust: Literal["owner_confirmed", "untrusted"]
    sensitivity: Sensitivity
    created_at: datetime
    expires_at: datetime
    retain_until: datetime
    stale_reason: Literal["expired", "superseded", "conflict", "shadowed"] | None = None


class FactPage(StrictDTO):
    items: list[Fact]
    next_cursor: UUID | None


class Erasure(StrictDTO):
    versions_erased: int
