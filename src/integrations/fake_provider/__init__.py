"""Synthetic protected action adapter. No public endpoints or external services."""

import re
from hashlib import sha256
from uuid import UUID

import psycopg
from sqlalchemy import URL

from integrations.provider_types import FakeMode as FakeMode
from integrations.provider_types import ProviderResult as ProviderResult
from integrations.provider_types import ProviderState as ProviderState
from integrations.provider_types import ReadUnavailable

from .credentials import FixtureCredential, executor_credential


def receipt_digest(action_id: UUID, target_key: str, action_hash: str) -> str:
    """Stable logical marker. Attempt/fence changes must not change the approved effect."""
    marker = f"fake_publish:v1\0{action_id}\0{target_key}\0{action_hash}"
    return sha256(marker.encode("utf-8")).hexdigest()


def _valid_marker(
    action_id: object, target_key: object, action_hash: object, fence: object
) -> bool:
    return (
        isinstance(action_id, UUID)
        and type(target_key) is str
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", target_key) is not None
        and type(action_hash) is str
        and re.fullmatch(r"[0-9a-f]{64}", action_hash) is not None
        and type(fence) is int
        and 1 <= fence < 2**63
    )


# A malformed marker can only come from a trusted-code defect. It proves nothing about
# the provider, so the adapter answers AMBIGUOUS (manual review) without connecting,
# as the Git adapter does, instead of raising through the ProviderResult port.
_MALFORMED = ProviderResult(ProviderState.AMBIGUOUS)


async def _observe(
    db: psycopg.AsyncConnection, action_id: UUID, target_key: str, action_hash: str, fence: int
) -> ProviderResult:
    if not _valid_marker(action_id, target_key, action_hash, fence):
        raise ValueError("INVALID_FAKE_PROVIDER_MARKER")
    existing = await db.execute(
        "SELECT target_key, action_hash, receipt_digest FROM fake_provider.effects WHERE action_id=%s",
        (action_id,),
    )
    effect = await existing.fetchone()
    if effect is not None:
        digest = receipt_digest(action_id, target_key, action_hash)
        if effect == (target_key, action_hash, digest):
            return ProviderResult(ProviderState.SUCCEEDED, digest)
        return ProviderResult(ProviderState.AMBIGUOUS)

    proofs = await db.execute(
        """SELECT target_key, action_hash, fence FROM fake_provider.no_effect
           WHERE action_id=%s ORDER BY fence DESC LIMIT 1""",
        (action_id,),
    )
    proof = await proofs.fetchone()
    if proof is not None:
        if proof[:2] != (target_key, action_hash) or proof[2] > fence:
            return ProviderResult(ProviderState.AMBIGUOUS)
        if proof[2] == fence:
            return ProviderResult(ProviderState.ABSENT)
    # A missing marker is not evidence of absence. Earlier proofs are never transferable.
    return ProviderResult(ProviderState.UNKNOWN)


class FakeProvider:
    """One independent transaction per call, under the fixture-only DB identity."""

    __slots__ = ("_credential", "_mode")

    def __init__(self, database_url: str | URL, mode: FakeMode = FakeMode.SUCCESS) -> None:
        self._credential = FixtureCredential.local(database_url)
        self._mode = FakeMode(mode)

    @classmethod
    def from_env(cls) -> "FakeProvider":
        # Fault injection is test-constructor only, never sourced from requests or workflows.
        return cls(executor_credential())

    async def check(self) -> None:
        try:
            async with await self._credential.connect() as db:
                await db.execute("SET TRANSACTION READ ONLY")
                check = await db.execute(
                    """SELECT current_user, has_table_privilege('fake_provider.effects','SELECT'),
                       has_table_privilege('fake_provider.effects','INSERT'),
                       has_table_privilege('fake_provider.no_effect','SELECT'),
                       has_table_privilege('fake_provider.no_effect','INSERT')"""
                )
                if await check.fetchone() != ("buddy_fake_provider", True, True, True, True):
                    raise RuntimeError("INVALID_FAKE_PROVIDER_IDENTITY")
        except psycopg.Error:
            raise RuntimeError("FAKE_PROVIDER_UNAVAILABLE") from None

    async def execute(
        self, action_id: UUID, target_key: str, action_hash: str, fence: int = 1
    ) -> ProviderResult:
        if not _valid_marker(action_id, target_key, action_hash, fence):
            return _MALFORMED
        try:
            async with await self._credential.connect() as db:
                # Only the synthetic store serializes same-marker writes. No operational
                # DB transaction, approval or claim lock is held during this adapter call.
                await db.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(action_id),)
                )
                observed = await _observe(db, action_id, target_key, action_hash, fence)
                if observed.state == ProviderState.ABSENT:
                    return ProviderResult(ProviderState.DEFINITE_FAILURE)
                if observed.state != ProviderState.UNKNOWN or self._mode == FakeMode.UNKNOWN:
                    return observed
                if self._mode in {FakeMode.DEFINITE_FAILURE, FakeMode.TIMEOUT_BEFORE_EFFECT}:
                    await db.execute(
                        """INSERT INTO fake_provider.no_effect(action_id,target_key,action_hash,fence)
                           VALUES (%s,%s,%s,%s)""",
                        (action_id, target_key, action_hash, fence),
                    )
                    if self._mode == FakeMode.DEFINITE_FAILURE:
                        return ProviderResult(ProviderState.DEFINITE_FAILURE)
                else:
                    digest = receipt_digest(action_id, target_key, action_hash)
                    await db.execute(
                        """INSERT INTO fake_provider.effects(action_id,target_key,action_hash,receipt_digest)
                           VALUES (%s,%s,%s,%s)""",
                        (action_id, target_key, action_hash, digest),
                    )
                    if self._mode == FakeMode.SUCCESS:
                        return ProviderResult(ProviderState.SUCCEEDED, digest)
            # Both timeout simulations commit first. Only reconciliation knows which one.
            return ProviderResult(ProviderState.UNKNOWN)
        except psycopg.Error:
            # Even COMMIT itself may have lost its acknowledgement.
            return ProviderResult(ProviderState.UNKNOWN)

    async def reconcile(
        self, action_id: UUID, target_key: str, action_hash: str, fence: int = 1
    ) -> ProviderResult:
        if not _valid_marker(action_id, target_key, action_hash, fence):
            return _MALFORMED
        try:
            async with await self._credential.connect() as db:
                await db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                return await _observe(db, action_id, target_key, action_hash, fence)
        except psycopg.Error:
            raise ReadUnavailable from None
