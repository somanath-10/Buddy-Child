from queue import Empty, Full, Queue

from buddy.module_events.ports import ProgressHint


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
