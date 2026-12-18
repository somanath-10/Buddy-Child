"""Signals are opaque wakeups, never authorizations or business decisions."""

from uuid import UUID


def canonical_id(value: str) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False
