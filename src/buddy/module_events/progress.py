import logging
from datetime import UTC, datetime
from queue import Empty, Full, Queue
from uuid import UUID

from buddy.module_events.ports import ProgressHint, VolatileEventBus


class BoundedProgressBus:
    """A caller may discard a hint when the local queue is full."""

    def __init__(self, capacity: int = 64) -> None:
        if capacity < 1:
            raise ValueError("capacity must be positive")
        self._hints: Queue[ProgressHint] = Queue(maxsize=capacity)

    def publish(self, hint: ProgressHint) -> bool:
        try:
            self._hints.put_nowait(hint)
        except Full:
            return False
        return True

    def poll(self) -> ProgressHint | None:
        try:
            return self._hints.get_nowait()
        except Empty:
            return None


def publish_goal_progress(bus: VolatileEventBus, goal_id: UUID, version: int) -> None:
    """Best effort after commit only. A lost hint must not turn a success into HTTP 500."""
    try:
        bus.publish(
            ProgressHint(goal_id=goal_id, observed_version=version, occurred_at=datetime.now(UTC))
        )
    except Exception:
        logging.getLogger(__name__).warning("Volatile progress hint unavailable")
