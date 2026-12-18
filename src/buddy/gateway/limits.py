import asyncio
from collections import OrderedDict
from collections.abc import Callable
from time import monotonic

from fastapi import Request
from starlette.requests import ClientDisconnect

from buddy.inbox.contracts import MAX_BODY_BYTES


class RequestRejected(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status, self.code, self.message = status, code, message


class RateLimit:
    """Bounded fixed windows for a single local API process."""

    def __init__(
        self,
        limit: int,
        *,
        capacity: int = 4096,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._limit, self._capacity, self._clock = limit, capacity, clock
        self._windows: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def allow(self, key: str) -> bool:
        now = self._clock()
        while self._windows and next(iter(self._windows.values()))[0] <= now:
            self._windows.popitem(last=False)
        window = self._windows.get(key)
        if window is None:
            if len(self._windows) >= self._capacity:
                return False
            self._windows[key] = (now + 60, 1)
            return True
        expires, count = window
        if count >= self._limit:
            return False
        self._windows[key] = (expires, count + 1)
        return True


async def bounded_json_body(request: Request) -> bytes:
    content_types = request.headers.getlist("content-type")
    encoding = request.headers.getlist("content-encoding")
    if (
        len(content_types) != 1
        or content_types[0].split(";", 1)[0].strip().lower() != "application/json"
        or encoding not in ([], ["identity"])
    ):
        raise RequestRejected(415, "UNSUPPORTED_MEDIA_TYPE", "Send an uncompressed JSON body.")
    lengths = request.headers.getlist("content-length")
    if lengths:
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
            raise RequestRejected(400, "INVALID_CONTENT_LENGTH", "Invalid content length.")
        if len(lengths[0]) > 10 or int(lengths[0]) > MAX_BODY_BYTES:
            raise RequestRejected(413, "BODY_TOO_LARGE", "Request body exceeds the limit.")

    received = bytearray()
    try:
        async with asyncio.timeout(5):
            async for part in request.stream():
                if len(received) + len(part) > MAX_BODY_BYTES:
                    raise RequestRejected(413, "BODY_TOO_LARGE", "Request body exceeds the limit.")
                received.extend(part)
    except (TimeoutError, ClientDisconnect) as error:
        raise RequestRejected(408, "BODY_TIMEOUT", "Request body was incomplete.") from error
    return bytes(received)
