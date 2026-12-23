"""Executor-owned state machine. Each operation runs inside its caller's short transaction."""

from dataclasses import dataclass, field
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.audit.repository import AuditEvent, append_audit
from buddy.policy.canonical import Action, action_hash, expected_receipt
from executor import resource_claims
from integrations.fake_provider import receipt_digest
from integrations.github.reconcile import external_ref

MAX_READS = 2
# Half of the one-hour life of an owner release.
UNREAD_RELEASE_SECONDS = 1800
LEASE_SECONDS = 30

_EVENTS: dict[str, AuditEvent] = {
    "RESERVED": "action_reserved",
    "EXECUTING": "action_executing",
    "UNKNOWN": "action_unknown",
    "FAILED_DEFINITE": "action_failed",
    "SUCCEEDED": "action_succeeded",
    "MANUAL_REVIEW": "action_review",
}


@dataclass(frozen=True, slots=True)
class Claim:
    action_id: UUID
    action_hash: str
    resource_key: str
    approval_id: UUID
    fence: int
    claim_token: UUID
    attempt_no: int
    reconcile_count: int = 0
    # In-memory only; never include PR text or source metadata in SQL, logs or history.
    github: Action | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.github is not None and (
            self.github.payload.operation == "fake_publish"
            or self.github.action_id != str(self.action_id)
            or self.github.payload.target_id != self.resource_key
            or action_hash(self.github) != self.action_hash
        ):
            raise ValueError("INVALID_GITHUB_CLAIM")

    def parameters(self) -> dict[str, object]:
        return {
            "action_id": self.action_id,
            "action_hash": self.action_hash,
            "resource_key": self.resource_key,
            "approval_id": self.approval_id,
            "fence": self.fence,
            "claim_token": self.claim_token,
            "attempt_no": self.attempt_no,
        }

    @property
    def digest(self) -> str:
        if self.github is not None:
            return expected_receipt(self.github)
        return receipt_digest(self.action_id, self.resource_key, self.action_hash)

    @property
    def external_ref(self) -> str:
        if self.github is not None:
            payload = self.github.payload
            if payload.operation == "github.publish_branch":
                return external_ref(self.action_id, payload.commit_sha)
            if payload.operation == "github.create_pull_request":
                return external_ref(self.action_id, payload.head_sha)
            raise ValueError("INVALID_GITHUB_CLAIM")
        return f"fake_publish:{self.action_id}"


@dataclass(frozen=True, slots=True)
class Entry:
    claim: Claim
    state: str
    stale: bool
    retryable: bool


async def locked(
    conn: AsyncConnection,
    action_id: UUID,
    action_hash: str,
    target: str,
    *,
    github: Action | None = None,
) -> Entry | None:
    row = (
        (
            await conn.execute(
                text("""
        SELECT l.*, c.fence IS NOT NULL AS owns_resource,
               l.updated_at < clock_timestamp() - make_interval(secs => :lease) AS stale
        FROM executor.action_ledger l
        LEFT JOIN executor.resource_claims c
          ON (c.resource_key, c.action_id, c.fence)=(l.resource_key, l.action_id, l.fence)
        WHERE l.action_id=:id FOR UPDATE OF l
        """),
                {"id": action_id, "lease": LEASE_SECONDS},
            )
        )
        .mappings()
        .one_or_none()
    )
    if not row:
        return None
    claim = Claim(
        action_id,
        action_hash,
        target,
        row["approval_id"],
        row["fence"],
        row["claim_token"],
        row["attempt_no"],
        row["reconcile_count"],
        github=github,
    )
    state = row["state"]
    if (
        row["action_hash"] != action_hash
        or row["resource_key"] != target
        or (
            state == "SUCCEEDED"
            and (row["receipt_digest"] != claim.digest or row["external_ref"] != claim.external_ref)
        )
        or (state not in {"SUCCEEDED", "FAILED_DEFINITE"} and not row["owns_resource"])
    ):
        return Entry(claim, "DENIED", False, False)
    return Entry(claim, state, row["stale"], row["retryable"])


async def reserve(
    conn: AsyncConnection,
    action_id: UUID,
    action_hash: str,
    target: str,
    approval_id: UUID,
    attempt_no: int,
    *,
    github: Action | None = None,
) -> Claim | None:
    fence = await resource_claims.acquire(conn, target, action_id)
    if fence is None:
        return None
    claim = Claim(
        action_id, action_hash, target, approval_id, fence, uuid4(), attempt_no, github=github
    )
    params = claim.parameters()
    changed = await conn.scalar(
        text("""
        INSERT INTO executor.action_ledger
            (action_id, action_hash, resource_key, approval_id, state, fence, claim_token, attempt_no)
        VALUES (:action_id,:action_hash,:resource_key,:approval_id,'RESERVED',:fence,
                :claim_token,:attempt_no)
        ON CONFLICT (action_id) DO UPDATE
            SET state='RESERVED', approval_id=:approval_id, fence=:fence, claim_token=:claim_token,
                attempt_no=:attempt_no, reconcile_count=0, retryable=false, updated_at=clock_timestamp()
            WHERE action_ledger.state='FAILED_DEFINITE' AND action_ledger.retryable
              AND action_ledger.action_hash=:action_hash AND action_ledger.resource_key=:resource_key
              AND action_ledger.approval_id<>:approval_id AND action_ledger.attempt_no+1=:attempt_no
        RETURNING fence
        """),
        params,
    )
    if changed != fence:
        raise RuntimeError("STALE_RESERVATION")
    await conn.execute(
        text("""
        INSERT INTO executor.action_attempts(action_id, attempt_no, fence, approval_id, state)
        VALUES (:action_id,:attempt_no,:fence,:approval_id,'RESERVED')
        """),
        params,
    )
    await append_audit(conn, uuid4(), "action_reserved", "allowed", target_id=action_id)
    return claim


async def move(
    conn: AsyncConnection,
    claim: Claim,
    prior: str,
    state: str,
    *,
    retryable: bool = False,
    reader: Claim | None = None,
) -> bool:
    """CAS both the attempt fence and current worker token. No caller-supplied receipt."""
    terminal = state in {"SUCCEEDED", "FAILED_DEFINITE"}
    params = {
        **claim.parameters(),
        "prior": prior,
        "state": state,
        "retryable": retryable,
        "ref": claim.external_ref if state == "SUCCEEDED" else None,
        "digest": claim.digest if state == "SUCCEEDED" else None,
        "next_token": (reader or claim).claim_token,
        "reads": (reader or claim).reconcile_count,
        "ended": terminal or state == "MANUAL_REVIEW",
    }
    changed = await conn.scalar(
        text("""
        UPDATE executor.action_ledger
        SET state=:state, external_ref=:ref, receipt_digest=:digest, retryable=:retryable,
            updated_at=clock_timestamp(), claim_token=:next_token, reconcile_count=:reads
        WHERE action_id=:action_id AND action_hash=:action_hash AND resource_key=:resource_key
          AND approval_id=:approval_id AND state=:prior AND attempt_no=:attempt_no
          AND fence=:fence AND claim_token=:claim_token RETURNING fence
        """),
        params,
    )
    if changed is None:
        return False
    updated = await conn.scalar(
        text("""
        UPDATE executor.action_attempts SET state=:state,
            ended_at=CASE WHEN :ended THEN clock_timestamp() ELSE NULL END
        WHERE action_id=:action_id AND attempt_no=:attempt_no AND fence=:fence
            AND approval_id=:approval_id AND state=:prior RETURNING fence
        """),
        params,
    )
    if updated != claim.fence:
        raise RuntimeError("STALE_ATTEMPT")
    if terminal or state in {"UNKNOWN", "MANUAL_REVIEW"}:
        await resource_claims.disposition(
            conn, claim.resource_key, claim.action_id, claim.fence, release=terminal
        )
    if state in _EVENTS:
        await append_audit(
            conn,
            uuid4(),
            _EVENTS[state],
            "quarantined"
            if state in {"UNKNOWN", "MANUAL_REVIEW"}
            else "denied"
            if state == "FAILED_DEFINITE"
            else "allowed",
            target_id=claim.action_id,
        )
    if prior == "RECONCILING" and terminal:
        await append_audit(conn, uuid4(), "action_reconciled", "allowed", target_id=claim.action_id)
    return True


async def release_target(conn: AsyncConnection, claim: Claim, *, answered: bool) -> bool:
    """Free a quarantined target on a live owner decision. The outcome stays unknown.

    If the last read got no answer, keep trying before relying on the owner's check alone.
    """
    released = await conn.scalar(
        text("""
        UPDATE executor.action_ledger l SET released_by=r.id, updated_at=clock_timestamp()
        FROM policy.target_releases r
        WHERE l.action_id=:action_id AND l.action_hash=:action_hash
          AND l.resource_key=:resource_key AND l.approval_id=:approval_id
          AND l.attempt_no=:attempt_no AND l.fence=:fence AND l.claim_token=:claim_token
          AND l.state='MANUAL_REVIEW' AND l.released_by IS NULL
          AND r.id=(SELECT id FROM policy.target_releases
                    WHERE action_id=:action_id AND action_hash=:action_hash
                      AND attempt_no=:attempt_no AND expires_at>clock_timestamp()
                      AND (:answered OR created_at
                           < clock_timestamp()-make_interval(secs=>:unread_wait))
                    ORDER BY created_at,id LIMIT 1)
        RETURNING l.fence
        """),
        {**claim.parameters(), "answered": answered, "unread_wait": UNREAD_RELEASE_SECONDS},
    )
    if released is None:
        return False
    await resource_claims.disposition(
        conn, claim.resource_key, claim.action_id, claim.fence, release=True
    )
    await append_audit(conn, uuid4(), "target_released", "allowed", target_id=claim.action_id)
    return True


async def recover(conn: AsyncConnection, entry: Entry) -> str:
    if entry.stale and entry.state == "RESERVED":
        # A send starts only after the RESERVED -> EXECUTING CAS commits under this
        # row lock, so a row still RESERVED proves nothing was sent. The CAS also
        # fences the expired worker. A retry still needs a fresh approval.
        if not await move(
            conn, entry.claim, "RESERVED", "FAILED_DEFINITE", retryable=entry.claim.github is None
        ):
            raise RuntimeError("STALE_RECOVERY")
        return "FAILED_DEFINITE"
    if entry.stale and entry.state in {"EXECUTING", "RECONCILING"}:
        # Expiry fences the previous worker, never licenses another send.
        if not await move(conn, entry.claim, entry.state, "UNKNOWN"):
            raise RuntimeError("STALE_RECOVERY")
        return "UNKNOWN"
    return entry.state
