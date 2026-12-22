import logging
from collections import deque
from datetime import UTC, datetime
from threading import Lock
from uuid import UUID

from buddy.module_events.ports import ProgressHint, VolatileEventBus


class BoundedProgressBus:
    """Keep the newest hints in a bounded buffer; a full buffer discards its oldest hint.

    Nothing may depend on a hint: readers reload authoritative state. With no
    subscriber draining the buffer it still never fills up with stale hints.
    """

    def __init__(self, capacity: int = 64) -> None:
        if capacity < 1:
            raise ValueError("capacity must be positive")
        self._hints: deque[ProgressHint] = deque(maxlen=capacity)
        self._lock = Lock()
        self.dropped = 0

    def publish(self, hint: ProgressHint) -> bool:
        """Return False when an older hint was discarded to make room."""
        with self._lock:
            full = len(self._hints) == self._hints.maxlen
            self._hints.append(hint)
            if full:
                self.dropped += 1
            return not full

    def poll(self) -> ProgressHint | None:
        with self._lock:
            return self._hints.popleft() if self._hints else None


def publish_goal_progress(bus: VolatileEventBus, goal_id: UUID, version: int) -> None:
    """Best effort after commit only. A lost hint must not turn a success into HTTP 500."""
    try:
        bus.publish(
            ProgressHint(goal_id=goal_id, observed_version=version, occurred_at=datetime.now(UTC))
        )
    except Exception:
        logging.getLogger(__name__).warning("Volatile progress hint unavailable")
