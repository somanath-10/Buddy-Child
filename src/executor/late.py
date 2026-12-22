"""Read-only settlement of effects whose workflow has already ended.

A quarantined effect keeps its target locked. That is deliberate, but the provider
may later be able to prove what happened. This module only reads: it can record a
proven result and release the target, and it has no path to a send. Without proof, only
a live owner decision for that exact attempt can free the target.
"""

import asyncio
import logging
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from executor import ledger
from executor.service import Executor, snapshot_action
from integrations.provider_types import ProviderResult, ProviderState

_LOG = logging.getLogger(__name__)
_PAGE_SIZE = 8
_POLL_SECONDS = 60
_FIRST_DELAY = 60.0
_MAX_DELAY = 3600.0
# Reads that never get an answer do not spend the read budget, so age quarantines them.
_UNREADABLE_AFTER = 3600
_UNRESOLVED = ("RESERVED", "EXECUTING", "UNKNOWN", "RECONCILING", "MANUAL_REVIEW")


async def recheck(executor: Executor, action_id: UUID) -> str:
    """One bounded provider read of one unresolved action whose goal has ended."""
    state, _ = await _read(executor, action_id)
    if state == "UNKNOWN" and await _quarantine_unreadable(executor, action_id):
        return "MANUAL_REVIEW"
    return state


async def _quarantine_unreadable(executor: Executor, action_id: UUID) -> bool:
    """Hand a long-unreadable effect to the owner. It proves nothing and sends nothing."""
    async with executor.engine.begin() as conn:
        snapshot = await snapshot_action(conn, action_id)
        if snapshot is None or snapshot.entry is None or snapshot.entry.state != "UNKNOWN":
            return False
        claim = snapshot.entry.claim
        aged = await conn.scalar(
            text("""
                SELECT started_at < clock_timestamp()-make_interval(secs=>:age)
                FROM executor.action_attempts WHERE action_id=:id AND attempt_no=:attempt
            """),
            {"id": action_id, "attempt": claim.attempt_no, "age": _UNREADABLE_AFTER},
        )
        return aged is True and await ledger.move(conn, claim, "UNKNOWN", "MANUAL_REVIEW")


async def _read(executor: Executor, action_id: UUID) -> tuple[str, bool]:
    """The state after one read, and whether the provider actually answered it."""
    async with executor.engine.begin() as conn:
        snapshot = await snapshot_action(conn, action_id)
        if snapshot is None or snapshot.entry is None:
            return "NOT_ELIGIBLE", False
        claim, state = snapshot.entry.claim, snapshot.entry.state
        if state not in _UNRESOLVED or not await conn.scalar(
            text("""
                SELECT g.status IN ('COMPLETED','CANCELLED','PARTIAL','FAILED','REQUIRES_REVIEW')
                FROM goals.goals g JOIN policy.action_proposals p ON p.goal_id=g.id
                WHERE p.id=:id
            """),
            {"id": action_id},
        ):
            return (state if state in {"SUCCEEDED", "FAILED_DEFINITE"} else "NOT_ELIGIBLE"), False
    if state != "MANUAL_REVIEW":
        return await executor.reconcile(str(action_id)), False

    git = claim.github
    try:
        async with asyncio.timeout(5):
            if git is None:
                result = await executor.provider.reconcile(
                    claim.action_id, claim.resource_key, claim.action_hash, claim.fence
                )
            elif executor.github is not None:
                result = await executor.github.reconcile(
                    git, claim.resource_key, claim.action_hash, claim.fence
                )
            else:
                return state, False
    except Exception:
        # A failed read proves nothing. Never log adapter text.
        return state, False
    if not isinstance(result, ProviderResult):
        return state, False
    if result.state is ProviderState.SUCCEEDED and result.receipt_digest == claim.digest:
        proven = "SUCCEEDED"
    elif git is None and result.state is ProviderState.ABSENT and result.receipt_digest is None:
        # Only a fenced no-effect record is proof. Git absence never is.
        proven = "FAILED_DEFINITE"
    else:
        return state, True
    async with executor.engine.begin() as conn:
        # Compare-and-set on the same fence and token that the read was made for.
        if not await ledger.move(conn, claim, "MANUAL_REVIEW", proven):
            return "STALE", True
    return proven, True


async def release(executor: Executor, action_id: UUID) -> str:
    """Prefer proof. Otherwise apply the owner's decision without claiming an outcome."""
    state, answered = await _read(executor, action_id)
    if state != "MANUAL_REVIEW":
        return state
    async with executor.engine.begin() as conn:
        snapshot = await snapshot_action(conn, action_id)
        if snapshot is None or snapshot.entry is None or snapshot.entry.state != state:
            return "NOT_ELIGIBLE"
        claim = snapshot.entry.claim
        return "RELEASED" if await ledger.release_target(conn, claim, answered=answered) else state


class LateReconciler:
    """One slow rotating page. Backoff is in memory; a restart only adds reads."""

    def __init__(self, executor: Executor) -> None:
        self._executor = executor
        self._due: dict[UUID, tuple[float, float]] = {}
        self._after: UUID | None = None

    async def apply_releases(self) -> None:
        async with self._executor.engine.connect() as conn:
            if not await conn.scalar(
                text("SELECT to_regclass('policy.target_releases') IS NOT NULL")
            ):
                return
            rows = await conn.execute(
                text("""
                    SELECT l.action_id FROM policy.target_releases r
                    JOIN executor.action_ledger l
                      ON (l.action_id,l.action_hash,l.attempt_no)=(r.action_id,r.action_hash,r.attempt_no)
                    WHERE r.expires_at>clock_timestamp() AND l.state='MANUAL_REVIEW'
                      AND l.released_by IS NULL
                    -- Random order, so releases that keep waiting cannot starve the rest.
                    GROUP BY l.action_id ORDER BY random() LIMIT :size
                """),
                {"size": _PAGE_SIZE},
            )
            pending = [row.action_id for row in rows]
        for action in pending:
            try:
                result = await release(self._executor, action)
            except SQLAlchemyError:
                # One refused decision, such as a revoked owner, must not stop the others.
                result = "REFUSED"
            _LOG.warning("Owner release of a quarantined target: %s", result)

    async def poll(self) -> None:
        await self.apply_releases()
        now = asyncio.get_running_loop().time()
        async with self._executor.engine.connect() as conn:
            rows = await conn.execute(
                text("""
                    SELECT l.action_id FROM executor.action_ledger l
                    JOIN policy.action_proposals p ON p.id=l.action_id
                    JOIN goals.goals g ON g.id=p.goal_id
                    -- A released action no longer holds its target.
                    JOIN executor.resource_claims c
                      ON (c.action_id,c.resource_key,c.fence)=(l.action_id,l.resource_key,l.fence)
                    WHERE l.state NOT IN ('SUCCEEDED','FAILED_DEFINITE')
                      AND l.updated_at < clock_timestamp()-make_interval(secs=>:lease)
                      AND g.status IN ('COMPLETED','CANCELLED','PARTIAL','FAILED','REQUIRES_REVIEW')
                      AND (CAST(:after AS uuid) IS NULL OR l.action_id > :after)
                    ORDER BY l.action_id LIMIT :size
                """),
                {"after": self._after, "size": _PAGE_SIZE, "lease": ledger.LEASE_SECONDS},
            )
            page = [row.action_id for row in rows]
        self._after = page[-1] if len(page) == _PAGE_SIZE else None
        for action in page:
            due, delay = self._due.get(action, (now, _FIRST_DELAY))
            if due > now:
                continue
            try:
                result = await recheck(self._executor, action)
            except Exception as error:
                # Back off this action alone. Never log adapter or database text.
                _LOG.warning("Late reconciliation of one action failed: %s", type(error).__name__)
                result = "FAILED"
            if result in {"SUCCEEDED", "FAILED_DEFINITE"}:
                self._due.pop(action, None)
                _LOG.warning("Quarantined action settled by a later provider read: %s", result)
            else:
                self._due[action] = (now + delay, min(delay * 2, _MAX_DELAY))

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.poll()
            except (SQLAlchemyError, OSError, RuntimeError):
                _LOG.warning("Late reconciliation unavailable; retrying on the next rotation")
            try:
                async with asyncio.timeout(_POLL_SECONDS):
                    await stop.wait()
            except TimeoutError:
                pass
