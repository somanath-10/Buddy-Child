"""Sealed fixture runner. No database, provider or container engine clients."""

from agent_runtime.runner import FixtureRunner
from agent_runtime.tools import RuntimeDenied

__all__ = ["FixtureRunner", "RuntimeDenied"]
