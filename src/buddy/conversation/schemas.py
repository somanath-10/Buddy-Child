from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

Intent = Literal["review_repository", "explain", "clarify"]


def without_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("NUL is unsupported")
    return value


ShortText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=240),
    AfterValidator(without_nul),
]
Target = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")]
OwnerWords = Annotated[str, StringConstraints(min_length=1, max_length=4000)]


class StrictDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DraftConstraints(StrictDTO):
    deploy: Literal[False] = False


class IntentProposal(StrictDTO):
    intent: Intent
    target: Target | None = None
    criteria: list[ShortText] = Field(default_factory=list, max_length=8)
    constraints: DraftConstraints = Field(default_factory=DraftConstraints)
    ambiguities: list[ShortText] = Field(default_factory=list, max_length=8)
    confidence: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None = None

    @model_validator(mode="after")
    def validate_status(self) -> "IntentProposal":
        if self.intent == "clarify" and self.target is not None:
            raise ValueError("clarification cannot name a resolved target")
        return self

    @property
    def draft_status(self) -> Literal["DRAFT", "CLARIFY"]:
        if (
            self.intent == "clarify"
            or self.ambiguities
            or (self.intent == "review_repository" and not self.target)
        ):
            return "CLARIFY"
        return "DRAFT"


class ConversationCommand(StrictDTO):
    project_id: UUID


class MessageCommand(StrictDTO):
    owner_words: OwnerWords = Field(validation_alias=AliasChoices("owner_words", "text"))


class DraftCommand(ConversationCommand, MessageCommand):
    pass


class DraftEdit(IntentProposal):
    expected_version: Annotated[int, Field(ge=1, le=1000000)]
    # Confidence is the model's advisory hint. An owner edit clears it; the route
    # refuses a non-null value with 422 DRAFT_CONFIDENCE_READ_ONLY.
    confidence: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None = Field(
        default=None,
        description=(
            "Read-only model hint. An owner edit clears it; send null or omit it. "
            "A non-null value is refused with 422 DRAFT_CONFIDENCE_READ_ONLY."
        ),
    )


class ConversationSummary(ConversationCommand):
    id: UUID


class ConversationMessage(ConversationCommand, MessageCommand):
    id: UUID
    conversation_id: UUID
    actor_id: UUID


class IntentDraft(IntentProposal):
    id: UUID
    project_id: UUID
    actor_id: UUID
    owner_message_id: UUID | None
    source_suggestion_id: UUID | None
    source_ref: UUID | None
    version: int
    status: Literal["DRAFT", "CLARIFY", "COMMITTED"]


class DraftPage(StrictDTO):
    items: list[IntentDraft]
    next_cursor: UUID | None
