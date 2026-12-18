from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Actor:
    id: UUID


class ProjectPermission(StrEnum):
    READ = "read"
    REVIEW = "review"


@dataclass(frozen=True, slots=True)
class ProjectScope:
    project_id: UUID
    actor: Actor
