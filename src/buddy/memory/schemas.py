import re
import unicodedata
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, Field, StringConstraints, field_validator, model_validator

from buddy.conversation.schemas import StrictDTO

# Defense in depth for known credential fields/shapes, not a general DLP guarantee.
# Neither this text nor the search query is eligible for model or telemetry export.
# Not compiled with re.VERBOSE: literal spaces (PEM headers, "api key") are significant.
_CREDENTIAL_PATTERNS = (
    # A credential-named field that is labelled or assigned, e.g. `api_key=`, `"Token":`.
    r"(?:\b|_)(?:api[ _-]?key|password|passwd|passphrase|secret(?:[ _-]?key)?"
    r"|(?:access|auth|refresh|session|private|client|api)[ _-]?(?:key|secret|token)"
    r"|token|authorization|cookie|credential)\b[\"']?\s*[:=]",
    # Prefixed password names, e.g. `dbpassword=`, `db_pass:`, `pwd=`.
    r"(?:pass(?:word|wd|phrase)|pwd|_pass)\b[\"']?\s*[:=]",
    r"\bbearer\s+\S+",
    # Well-known provider token prefixes (GitHub, GitLab, OpenAI, Stripe, Slack).
    r"\b(?:gh[pousr]_|github_pat_|glpat-|sk-|(?:sk|rk)_(?:live|test)_|xox[baprs]-)[a-z0-9_-]{6,}",
    r"\b(?:akia|asia)[a-z0-9]{16}\b",
    r"(?-i:\bAIza)[\w-]{35}",
    r"\beyJ[\w-]+\.[\w-]+\.[\w-]+",
    # PEM/OpenSSH/PGP/SSH2 private key armour (RSA, EC, DSA, ENCRYPTED, ...) and PuTTY keys.
    # Four literal dashes, not -{4,}, so a long run of dashes cannot backtrack quadratically.
    r"----\s*BEGIN[A-Z0-9 ]*PRIVATE ?KEY",
    r"\bPuTTY-User-Key-File-\d",
    r"\b[a-z]{2,16}://[^/\s]+:[^/\s]+@",
)
_CREDENTIAL = re.compile("|".join(f"(?:{p})" for p in _CREDENTIAL_PATTERNS), re.IGNORECASE)


# A topic names what the content is, so a credential name there marks the content itself.
_CREDENTIAL_TOPIC = re.compile(
    r"(?:^|[_.-])(?:api[_-]?key|password|passwd|passphrase|secret(?:[_-]?key)?"
    r"|(?:access|auth|refresh|session|private|client|api)[_-]?(?:key|secret|token)"
    r"|token|authorization|cookie|credential)$"
)
# Format characters that ordinary text needs: ZWNJ/ZWJ (emoji sequences, Persian and Indic
# spelling), the LRM/RLM/ALM bidi marks and the soft hyphen. Bidi embeddings, overrides,
# isolates and tag characters stay rejected.
_JOINERS = str.maketrans("", "", "\u200c\u200d\u200e\u200f\u061c\u00ad")


def safe_text(value: str) -> str:
    # Drop these marks before the checks, so that they cannot split a credential name.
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
