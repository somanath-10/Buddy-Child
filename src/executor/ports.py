"""Closed synthetic capabilities; never a generic tool or URL."""

from typing import Protocol
from uuid import UUID

from buddy.policy.canonical import Action
from integrations.provider_types import ProviderResult


class PublishPort(Protocol):
    async def execute(
        self, action_id: UUID, target_key: str, action_hash: str, fence: int, /
    ) -> ProviderResult: ...

    async def reconcile(
        self, action_id: UUID, target_key: str, action_hash: str, fence: int, /
    ) -> ProviderResult: ...


class GitWritePort(Protocol):
    async def execute(
        self, action: Action, target_key: str, action_hash: str, fence: int, /
    ) -> ProviderResult: ...

    async def reconcile(
        self, action: Action, target_key: str, action_hash: str, fence: int, /
    ) -> ProviderResult: ...
