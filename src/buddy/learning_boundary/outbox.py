"""Compose verification and experience delivery in the same local transaction."""

import logging
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.learning_boundary.scrubber import scrub_outcome

_LOG = logging.getLogger(__name__)


async def emit_outcome(conn: AsyncConnection, outcome_id: UUID) -> int | None:
    """Publish newly verified evidence or retry its previously quarantined projection.

    SQL owns sequence allocation and constrains the event to the immutable outcome.
    Only validation errors are quarantined. Database faults abort the caller's
    transaction instead of returning false success.
    """
    params = {"outcome": outcome_id}
    candidate = await conn.scalar(text("SELECT learning.prepare_outcome(:outcome)"), params)
    if candidate is None:
        return None
    try:
        payload = scrub_outcome(candidate)
    except ValueError:
        await conn.execute(text("SELECT learning.quarantine_outcome(:outcome)"), params)
        _LOG.warning("VERIFIED_EXPERIENCE_QUARANTINED")
        return None
    seq = await conn.scalar(
        text("SELECT learning.publish_outcome(:outcome, :canonical)"),
        {**params, "canonical": payload.decode("utf-8")},
    )
    if type(seq) is not int or seq < 1:
        raise RuntimeError("EXPERIENCE_SEQUENCE_MISSING")
    return seq
