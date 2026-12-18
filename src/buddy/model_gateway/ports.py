from dataclasses import dataclass
from typing import Protocol

from buddy.model_gateway.routing import Purpose


@dataclass(frozen=True, slots=True)
class ModelRequest:
    purpose: Purpose
    owner_text: str | None
    untrusted_text: str | None
    repair: bool
    max_output_tokens: int


@dataclass(frozen=True, slots=True)
class Completion:
    raw: str
    input_tokens: int
    output_tokens: int


class TransientProviderError(Exception):
    """Provider confirms no charge (for example, rate limiting)."""


class Provider(Protocol):
    async def complete(self, request: ModelRequest) -> Completion:
        """Honor cancellation promptly; any remote adapter must bound its own provider I/O."""
        ...
