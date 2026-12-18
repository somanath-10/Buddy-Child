"""Typed response for frozen pre-issue fixture API surfaces."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from buddy.inbox.contracts import InboxItem as CurrentInboxItem

type Channel = Literal["webhook", "email", "messaging"]


class InboxItem(CurrentInboxItem):
    channel: Channel


class InboxPage(BaseModel):
    items: list[InboxItem]
    next_cursor: UUID | None
