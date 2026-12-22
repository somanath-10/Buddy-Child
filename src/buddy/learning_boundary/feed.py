"""The only database operations of the narrowly scoped local feed role."""

import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from common.experience import MAX_SEQ, canonical, validate_ack, validate_page

MAX_RESPONSE = 256 * 1024
STREAM_ID = re.compile(r"stream_[0-9a-f]{32}")
_ERROR_STATUS = {
    "CHECKPOINT_REQUIRED": 409,
    "INVALID_CURSOR": 400,
    "INVALID_LIMIT": 400,
    "NOT_FOUND": 404,
    "ACK_REJECTED": 409,
    "LINEAGE_MISMATCH": 409,
}


class FeedError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def _fault() -> FeedError:
    return FeedError(503, "FEED_UNAVAILABLE")


def _encoded(value: object) -> bytes:
    result = canonical(value)
    if len(result) > MAX_RESPONSE:
        raise _fault()
    return result


def _data(raw: object) -> object:
    if isinstance(raw, dict) and "error" in raw:
        code = raw["error"]
        if len(raw) == 1 and isinstance(code, str) and code in _ERROR_STATUS:
            raise FeedError(_ERROR_STATUS[code], code)
        raise _fault()
    return raw


class Feed:
    def __init__(self, engine: AsyncEngine, consumer: str) -> None:
        self._engine = engine
        self._consumer = consumer

    async def streams(self, after: str, limit: int) -> bytes:
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                text("""
                    SELECT stream_id, high_watermark, retention_floor, through_seq
                    FROM learning.list_streams(:consumer, :after, :limit)
                """),
                {"consumer": self._consumer, "after": after, "limit": limit},
            )
            streams: list[dict[str, str | int]] = []
            prior = after
            for stream_id, watermark, floor, through in rows:
                if not (
                    len(streams) < limit
                    and isinstance(stream_id, str)
                    and STREAM_ID.fullmatch(stream_id)
                    and stream_id > prior
                    and all(type(value) is int for value in (watermark, floor, through))
                    and 0 <= through <= watermark <= MAX_SEQ
                    and 0 <= floor <= watermark
                ):
                    raise _fault()
                streams.append(
                    {
                        "stream_id": stream_id,
                        "high_watermark": watermark,
                        "retention_floor": floor,
                        "through_seq": through,
                    }
                )
                prior = stream_id
            return _encoded(
                {
                    "schema_version": 2,
                    "streams": streams,
                    "next_after": prior if len(streams) == limit else None,
                }
            )

    async def page(
        self, stream: str, after: int, limit: int, last: tuple[str, str] | None = None
    ) -> bytes:
        # Validate before commit: a malformed/unservable page must not extend served-through.
        async with self._engine.begin() as conn:
            if last is not None:
                matches = await conn.scalar(
                    text(
                        "SELECT learning.cursor_matches(:consumer, :stream, :after, :event, :digest)"
                    ),
                    {
                        "consumer": self._consumer,
                        "stream": stream,
                        "after": after,
                        "event": last[0],
                        "digest": last[1],
                    },
                )
                # NULL means not enrolled; read_page below gives the usual NOT_FOUND.
                if matches is False:
                    raise FeedError(_ERROR_STATUS["LINEAGE_MISMATCH"], "LINEAGE_MISMATCH")
            raw = await conn.scalar(
                text("SELECT learning.read_page(:consumer, :stream, :after, :limit)"),
                {"consumer": self._consumer, "stream": stream, "after": after, "limit": limit},
            )
            try:
                page = validate_page(_data(raw))
            except (ValueError, RecursionError) as error:
                raise _fault() from error
            if (
                page["stream_id"] != stream
                or page["after_seq"] != after
                or len(page["events"]) > limit
            ):
                raise _fault()
            return _encoded(page)

    async def ack(
        self, stream: str, through: int, event_id: str, digest: str, expected: bytes
    ) -> bytes:
        async with self._engine.begin() as conn:
            raw = await conn.scalar(
                text("SELECT learning.ack(:consumer, :stream, :through, :event, :digest)"),
                {
                    "consumer": self._consumer,
                    "stream": stream,
                    "through": through,
                    "event": event_id,
                    "digest": digest,
                },
            )
            try:
                receipt = _encoded(validate_ack(_data(raw)))
            except (ValueError, RecursionError) as error:
                raise _fault() from error
            if receipt != expected:
                raise _fault()
            return receipt
