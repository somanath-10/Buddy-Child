from dataclasses import dataclass
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from buddy.module_events.ports import CommandKind, DurableCommand

MAX_DELIVERY_ATTEMPTS = 8
# EXHAUSTED means "stalled": the fast budget is spent, so retry only this often.
STALLED_RETRY_SECONDS = 300


class CommandConflict(ValueError):
    """The same logical ID was reused with different immutable fields."""


class PostgresCommandStore:
    def __init__(self, transaction: Connection) -> None:
        if not transaction.in_transaction():
            raise ValueError("an active caller-owned transaction is required")
        self._transaction = transaction

    def append(self, command: DurableCommand) -> DurableCommand:
        if not self._transaction.in_transaction():
            raise ValueError("an active caller-owned transaction is required")
        self._transaction.execute(
            text("""
                INSERT INTO workflow_bridge.command_outbox (id, kind, subject_ref)
                VALUES (:id, :kind, :subject_ref) ON CONFLICT (id) DO NOTHING
                """),
            {"id": command.id, "kind": command.kind.value, "subject_ref": command.subject_ref},
        )
        if self.get(command.id) != command:
            raise CommandConflict("logical command ID already binds a different command")
        return command

    def get(self, command_id: UUID) -> DurableCommand | None:
        row = self._transaction.execute(
            text("SELECT kind, subject_ref FROM workflow_bridge.command_outbox WHERE id = :id"),
            {"id": command_id},
        ).one_or_none()
        if row is None:
            return None
        return DurableCommand(
            id=command_id, kind=CommandKind(row.kind), subject_ref=row.subject_ref
        )


async def append_start(conn: AsyncConnection, goal_id: UUID) -> UUID:
    """The goal commit owns this transaction, including rollback on enqueue failure."""
    return await _enqueue(conn, goal_id, goal_id, None)


async def append_signal(
    conn: AsyncConnection,
    goal_id: UUID,
    kind: Literal["answer", "cancel", "approval", "revoke"],
    subject_ref: UUID,
) -> UUID:
    """Bind a persisted answer/approval event UUID, or the goal being cancelled."""
    if kind not in ("answer", "cancel", "approval", "revoke") or (
        kind == "cancel" and goal_id != subject_ref
    ):
        raise ValueError("invalid signal reference")
    return await _enqueue(conn, goal_id, subject_ref, kind)


async def _enqueue(
    conn: AsyncConnection, goal_id: UUID, subject_ref: UUID, signal_kind: str | None
) -> UUID:
    if not conn.in_transaction():
        raise ValueError("an active caller-owned transaction is required")
    kind = CommandKind.WORKFLOW_SIGNAL if signal_kind else CommandKind.WORKFLOW_START
    command_id = uuid5(
        NAMESPACE_URL, f"buddy:goal:{goal_id}:{signal_kind or 'start'}:{subject_ref}"
    )
    stored = await conn.scalar(
        text("SELECT workflow_bridge.enqueue(:id, :goal, :kind, :subject, :signal)"),
        {
            "id": command_id,
            "goal": goal_id,
            "kind": kind.value,
            "subject": subject_ref,
            "signal": signal_kind,
        },
    )
    if stored != command_id:
        raise CommandConflict("unexpected persisted command identity")
    return command_id


@dataclass(frozen=True)
class Claim:
    command_id: UUID
    token: UUID
    goal_id: UUID
    attempts: int
    # Signals target the exact acknowledged start run, never a replacement.
    run_id: str | None


async def claim_one(
    engine: AsyncEngine, *, redrive: UUID | None = None, stalled: bool = False
) -> Claim | None:
    """Commit the lease before I/O. An ordinary claim never exceeds the fast budget.

    Reserve EXHAUSTED on the last fast claim, so even a process crash cannot reset
    or extend that budget. Only the slow stalled lane or an explicit operator UUID
    may continue. An active token blocks both until expiry; a CONFLICT or REJECTED
    command is never retried.
    """
    if stalled and redrive is not None:
        raise ValueError("choose one recovery path")
    token = uuid4()
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text("""
                WITH candidate AS (
                    SELECT d.command_id, s.run_id
                    FROM workflow_bridge.deliveries d
                    JOIN workflow_bridge.command_outbox c ON c.id = d.command_id
                    LEFT JOIN workflow_bridge.deliveries s ON s.goal_id = d.goal_id
                        AND s.signal_kind IS NULL AND s.delivered_at IS NOT NULL
                    WHERE d.delivered_at IS NULL AND d.run_id IS NULL
                      AND (d.signal_kind IS NULL OR s.run_id IS NOT NULL)
                      AND (
                          (CAST(:redrive AS uuid) IS NULL AND NOT :stalled
                           AND d.attempts < :budget AND d.retry_at <= clock_timestamp()
                           AND (d.last_error IS NULL OR d.last_error = 'TRANSIENT'))
                          OR
                          (d.command_id = :redrive AND d.last_error = 'EXHAUSTED'
                           AND d.attempts >= :budget
                           AND (d.claim_token IS NULL OR d.retry_at <= clock_timestamp()))
                          OR
                          (:stalled AND d.last_error = 'EXHAUSTED' AND d.attempts >= :budget
                           AND d.retry_at <= clock_timestamp())
                      )
                    ORDER BY d.retry_at, c.created_at, c.id
                    LIMIT 1 FOR UPDATE OF d SKIP LOCKED
                )
                UPDATE workflow_bridge.deliveries d
                SET claim_token = :token, retry_at = clock_timestamp() + interval '30 seconds',
                    attempts = d.attempts + 1,
                    last_error = CASE WHEN d.attempts + 1 >= :budget
                                      THEN 'EXHAUSTED' ELSE d.last_error END
                FROM candidate WHERE d.command_id = candidate.command_id
                RETURNING d.command_id, d.goal_id, d.attempts, candidate.run_id
            """),
                {
                    "token": token,
                    "redrive": redrive,
                    "stalled": stalled,
                    "budget": MAX_DELIVERY_ATTEMPTS,
                },
            )
        ).one_or_none()
    if row is None:
        return None
    return Claim(row.command_id, token, row.goal_id, row.attempts, row.run_id)


async def finish_claim(
    engine: AsyncEngine,
    claim: Claim,
    *,
    run_id: str | None = None,
    error: Literal["TRANSIENT", "EXHAUSTED", "CONFLICT", "REJECTED"] | None = None,
) -> bool:
    """Fence every ACK and failure against a concurrent reclaim."""
    if bool(run_id) == bool(error):
        raise ValueError("provide one run ID or one classified failure")
    if claim.run_id is not None and run_id is not None and run_id != claim.run_id:
        raise ValueError("a signal cannot acknowledge another run")
    async with engine.begin() as conn:
        result: UUID | None = await conn.scalar(
            text("""
                UPDATE workflow_bridge.deliveries d
                SET claim_token = NULL, last_error = :error, run_id = :run_id,
                    delivered_at = CASE WHEN :ok THEN clock_timestamp() ELSE NULL END,
                    retry_at = clock_timestamp() + :delay * interval '1 second'
                WHERE command_id = :id AND claim_token = :token AND delivered_at IS NULL
                  AND attempts = :attempts AND retry_at > clock_timestamp()
                  AND goal_id = :goal AND run_id IS NULL
                  AND (last_error IS NULL OR last_error IN ('TRANSIENT', 'EXHAUSTED'))
                  AND (
                      (d.signal_kind IS NULL AND CAST(:pinned AS text) IS NULL)
                      OR (d.signal_kind IS NOT NULL AND EXISTS (
                          SELECT 1 FROM workflow_bridge.deliveries s
                          WHERE s.goal_id = d.goal_id AND s.signal_kind IS NULL
                            AND s.delivered_at IS NOT NULL AND s.run_id = :pinned
                      ))
                  )
                RETURNING command_id
            """),
            {
                "ok": error is None,
                "run_id": run_id,
                "error": error,
                "delay": STALLED_RETRY_SECONDS
                if error == "EXHAUSTED"
                else 2 ** min(claim.attempts - 1, 6),
                "id": claim.command_id,
                "goal": claim.goal_id,
                "pinned": claim.run_id,
                "attempts": claim.attempts,
                "token": claim.token,
            },
        )
    return result == claim.command_id
