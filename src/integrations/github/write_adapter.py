"""Executor-only, insert-only simulator. No Git client, network provider or token path."""

import os
from enum import StrEnum
from typing import Self

import psycopg
from sqlalchemy import URL

from buddy.policy.canonical import Action
from integrations.github.reconcile import _Observation, fixture_url, inspect_effect, validate
from integrations.local_store import LocalStore
from integrations.provider_types import FakeMode, ProviderResult, ProviderState


class GitFault(StrEnum):
    """Constructor-only provider refusal before the synthetic commit point."""

    RATE_LIMITED = "rate_limited"
    AUTHORIZATION_REVOKED = "authorization_revoked"


class _Writer(LocalStore):
    role = "buddy_fake_provider"


class GitWriteAdapter(_Observation):
    def __init__(
        self, database_url: str | URL, mode: FakeMode | GitFault = FakeMode.SUCCESS
    ) -> None:
        self._credential = _Writer.local(database_url)
        self._mode = mode if isinstance(mode, GitFault) else FakeMode(mode)

    @classmethod
    def from_env(cls) -> Self:
        if os.getenv("BUDDY_ENABLE_FAKE_EXECUTOR") != "1":
            raise RuntimeError("GIT_FIXTURE_DISABLED")
        return cls(
            fixture_url(
                worker="buddy_executor_service",
                role=_Writer.role,
                variable="BUDDY_LOCAL_FAKE_PROVIDER_PASSWORD",
            )
        )

    async def execute(
        self, action: Action, target_key: str, action_hash: str, fence: int
    ) -> ProviderResult:
        try:
            effect, prior = validate(action, target_key, action_hash, fence)
        except ValueError:
            return ProviderResult(ProviderState.DEFINITE_FAILURE)
        unknown = ProviderResult(ProviderState.UNKNOWN)
        if self._mode in (FakeMode.UNKNOWN, FakeMode.TIMEOUT_BEFORE_EFFECT):
            return unknown
        try:
            async with await self._credential.connect() as db:
                # Serialize this branch and its PR only in the independent synthetic store.
                # No operational DB lock spans a provider request. Uniqueness and the
                # conditional INSERT protect the actual mutation, not just a pre-check.
                await db.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 8))", (effect.branch,)
                )
                observed = await inspect_effect(db, effect, prior, preflight=True)
                if observed is not None:
                    return observed
                if isinstance(self._mode, GitFault) or self._mode == FakeMode.DEFINITE_FAILURE:
                    return ProviderResult(ProviderState.DEFINITE_FAILURE)
                inserted = await db.execute(
                    """INSERT INTO fake_provider.github_effects (
                           action_id,target_key,action_hash,fence,installation_id,repository_id,
                           operation,branch,base_branch,base_sha,commit_sha,artifact_sha256,title,
                           body,receipt_digest)
                       SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                       FROM fake_provider.github_bases
                       WHERE installation_id=%s AND repository_id=%s AND base_sha=%s
                         AND (%s OR EXISTS (
                            SELECT 1 FROM fake_provider.github_effects
                            WHERE action_id=%s AND action_hash=%s AND commit_sha=%s
                              AND branch=%s AND base_sha=%s AND receipt_digest=%s))
                       ON CONFLICT DO NOTHING""",
                    (
                        *effect,
                        effect.installation_id,
                        effect.repository_id,
                        effect.base_sha,
                        prior is None,
                        (prior or effect).action_id,
                        (prior or effect).action_hash,
                        effect.commit_sha,
                        effect.branch,
                        effect.base_sha,
                        (prior or effect).receipt_digest,
                    ),
                )
                if inserted.rowcount != 1:
                    return ProviderResult(ProviderState.AMBIGUOUS)
            if self._mode == FakeMode.COMMIT_THEN_TIMEOUT:
                return unknown
            # An ACK alone is not success. Re-open a read-only snapshot after commit.
            return await self.reconcile(action, target_key, action_hash, fence)
        except psycopg.Error:
            # A connection failure can include loss of the commit acknowledgement.
            return unknown
