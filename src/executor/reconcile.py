"""Reconciliation is a bounded read of one exact marker, never another publish."""

import asyncio
from dataclasses import replace
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from executor import ledger
from executor.ledger import Claim
from executor.ports import GitWritePort, PublishPort
from integrations.provider_types import ProviderResult, ProviderState, ReadUnavailable


async def start_read(conn: AsyncConnection, claim: Claim) -> Claim | str:
    if claim.reconcile_count >= ledger.MAX_READS:
        if await ledger.move(conn, claim, "UNKNOWN", "MANUAL_REVIEW"):
            return "MANUAL_REVIEW"
        return "UNKNOWN"
    reader = replace(claim, claim_token=uuid4(), reconcile_count=claim.reconcile_count + 1)
    if await ledger.move(conn, claim, "UNKNOWN", "RECONCILING", reader=reader):
        return reader
    return "UNKNOWN"


async def observe(
    engine: AsyncEngine,
    provider: PublishPort,
    claim: Claim,
    *,
    read_only: bool,
    github: GitWritePort | None = None,
) -> str:
    # No transaction around the call. A timeout or untrusted reply is NOT proof
    # of absence. Cancellation/process death leaves a durable in-flight entry.
    unreachable = False
    try:
        async with asyncio.timeout(5):
            args = (claim.resource_key, claim.action_hash, claim.fence)
            if claim.github is None:
                publish = provider.reconcile if read_only else provider.execute
                result = await publish(claim.action_id, *args)
            elif github is not None:
                git = github.reconcile if read_only else github.execute
                result = await git(claim.github, *args)
            else:
                result = ProviderResult(ProviderState.UNKNOWN)
    except (ReadUnavailable, TimeoutError):
        result = ProviderResult(ProviderState.UNKNOWN)
        unreachable = read_only
    except Exception:
        # Classify even a lost COMMIT reply as uncertain. Never expose adapter
        # errors (which could contain credentials) to Temporal or audit logs.
        result = ProviderResult(ProviderState.UNKNOWN)

    prior = "RECONCILING" if read_only else "EXECUTING"
    failure = ProviderState.ABSENT if read_only else ProviderState.DEFINITE_FAILURE
    if (
        isinstance(result, ProviderResult)
        and result.state is ProviderState.SUCCEEDED
        and result.receipt_digest == claim.digest
    ):
        state = "SUCCEEDED"
    elif (
        isinstance(result, ProviderResult)
        # Git absence after a lost response is never proof that a send
        # cannot still land. Only preflight can prove a definite refusal.
        and (claim.github is None or not read_only)
        and result.state is failure
        and result.receipt_digest is None
    ):
        state = "FAILED_DEFINITE"
    else:
        spent = claim.reconcile_count >= ledger.MAX_READS and not unreachable
        state = "MANUAL_REVIEW" if spent else "UNKNOWN"
    async with engine.begin() as conn:
        retryable = state == "FAILED_DEFINITE" and claim.github is None
        # An outage is not an answer: give that read back instead of quarantining.
        reader = replace(claim, reconcile_count=claim.reconcile_count - 1) if unreachable else None
        if not await ledger.move(conn, claim, prior, state, retryable=retryable, reader=reader):
            # Never let a stale worker report its own stale success.
            return "UNKNOWN"
    return state
