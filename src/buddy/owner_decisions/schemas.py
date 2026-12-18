from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from buddy.conversation.schemas import StrictDTO

Reference = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$", max_length=100)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Version = Annotated[int, Field(ge=1, le=10000)]
QuestionKind = Literal["choice", "clarification", "evidence_review"]


class Question(StrictDTO):
    schema_version: Literal[2] = 2
    id: UUID = Field(serialization_alias="question_id")
    project_id: UUID
    goal_id: UUID
    task_id: Reference | None
    plan_revision: Annotated[int, Field(ge=1, le=3)]
    kind: QuestionKind
    question_text_ref: Reference
    choice_ids: Annotated[list[Reference], Field(max_length=10)]
    expires_at: AwareDatetime
    state: Literal["OPEN", "ANSWERED", "DECLINED", "EXPIRED", "CANCELLED"]
    version: Version
    decision_digest: Digest

    @model_validator(mode="after")
    def valid_choices(self) -> Self:
        if (self.kind == "clarification") != (not self.choice_ids) or len(
            set(self.choice_ids)
        ) != len(self.choice_ids):
            raise ValueError("invalid question choices")
        return self


class QuestionsPage(StrictDTO):
    items: Annotated[list[Question], Field(max_length=3)]


class AnswerCommand(StrictDTO):
    # The path and required header carry question_id and idempotency_key.
    schema_version: Literal[2] = 2
    decision_digest: Digest
    expected_version: Version
    response_kind: Literal["choice", "answer", "decline"]
    choice_id: Reference | None = None
    answer_ref: Reference | None = None

    @model_validator(mode="after")
    def valid_response(self) -> Self:
        if (self.response_kind == "choice") != (self.choice_id is not None) or (
            self.response_kind == "answer"
        ) != (self.answer_ref is not None):
            raise ValueError("invalid answer shape")
        return self


class AnswerReceipt(StrictDTO):
    question_id: UUID
    answer_id: UUID
    state: Literal["ANSWERED", "DECLINED"]
