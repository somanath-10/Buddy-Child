"""Exact, read-only observations of the two sealed Git fixture effects.

A lookup never permits redispatch. Missing rows can be in flight; provider ambiguity is
not evidence of absence. The workflow verifier uses a SELECT-only login.
"""

import os
from hashlib import sha256
from typing import NamedTuple, Self
from uuid import UUID, uuid5

import psycopg
from sqlalchemy import URL

from buddy.policy.canonical import (
    Action,
    CreatePullRequest,
    GithubOperation,
    PublishBranch,
    action_hash,
    parse_action,
)
from common.runtime_fixture import PATCH_BYTES
from integrations.github.objects import SOURCE_SHA256, build_commit
from integrations.local_store import LocalStore
from integrations.provider_types import ProviderResult, ProviderState, ReadUnavailable

INSTALLATION = "installation-a"
REPOSITORY = "demo-a"
BRANCH = "github.publish_branch"
PULL = "github.create_pull_request"


def receipt_digest(action_id: UUID, target_key: str, action_hash: str) -> str:
    marker = f"github:v1\0{action_id}\0{target_key}\0{action_hash}"
    return sha256(marker.encode()).hexdigest()


def external_ref(action_id: UUID, commit_sha: str) -> str:
    return f"github:{action_id}:{commit_sha}"


class Effect(NamedTuple):
    action_id: UUID
    target_key: str
    action_hash: str
    fence: int
    installation_id: str
    repository_id: str
    operation: GithubOperation
    branch: str
    base_branch: str
    base_sha: str
    commit_sha: str
    artifact_sha256: str
    title: str
    body: str
    receipt_digest: str


def _expected(action: Action, operation: GithubOperation, fence: int) -> Effect:
    """Reconstruct from the sealed profile, not caller-supplied repo, text or object names."""
    obj = build_commit(SOURCE_SHA256, PATCH_BYTES)
    goal = UUID(action.goal_id)
    revision = action.plan_revision
    key = uuid5(goal, f"{operation}:{revision}:verify")
    branch = f"buddy/{goal.hex}/r{revision}"
    title = "Review verified fixture patch"
    body = f"Verified patch SHA256: {obj.artifact_sha256}; action: {key}"
    payload: PublishBranch | CreatePullRequest
    if operation == BRANCH:
        payload = PublishBranch(
            operation="github.publish_branch",
            installation_id=INSTALLATION,
            repository_id=REPOSITORY,
            base_sha=obj.base_sha,
            commit_sha=obj.commit_sha,
            branch=branch,
            artifact_sha256=obj.artifact_sha256,
        )
    else:
        payload = CreatePullRequest(
            operation="github.create_pull_request",
            installation_id=INSTALLATION,
            repository_id=REPOSITORY,
            base_sha=obj.base_sha,
            head_sha=obj.commit_sha,
            head_branch=branch,
            base_branch="main",
            title=title,
            body=body,
        )
    expected = Action(
        schema_version=2,
        action_id=str(key),
        task_id="verify",
        goal_id=str(goal),
        project_id=str(UUID(action.project_id)),
        actor_scope_id=str(UUID(action.actor_scope_id)),
        plan_revision=revision,
        payload=payload,
    )
    digest = action_hash(expected)
    return Effect(
        key,
        payload.target_id,
        digest,
        fence,
        INSTALLATION,
        REPOSITORY,
        operation,
        branch,
        "main",
        obj.base_sha,
        obj.commit_sha,
        obj.artifact_sha256 if operation == BRANCH else "",
        title if operation == PULL else "",
        body if operation == PULL else "",
        receipt_digest(key, payload.target_id, digest),
    )


def validate(
    action: Action, target_key: str, digest: str, fence: int
) -> tuple[Effect, Effect | None]:
    if (
        type(action) is not Action
        or type(fence) is not int
        or not 1 <= fence < 2**63
        or type(target_key) is not str
        or type(digest) is not str
    ):
        raise ValueError("INVALID_GIT_MARKER")
    action = parse_action(action)
    if not isinstance(action.payload, (PublishBranch, CreatePullRequest)):
        raise ValueError("INVALID_GIT_OPERATION")
    effect = _expected(action, action.payload.operation, fence)
    if (
        target_key != effect.target_key
        or digest != effect.action_hash
        or digest != action_hash(action)
    ):
        raise ValueError("INVALID_GIT_BINDING")
    # A PR cannot assert its parent's marker or fence. Independently reconstruct that
    # action, then compare all fields except its separate, previously assigned fence.
    prior = _expected(action, "github.publish_branch", 0) if effect.operation == PULL else None
    return effect, prior


async def _base(db: psycopg.AsyncConnection) -> str | None:
    cursor = await db.execute(
        """SELECT base_sha FROM fake_provider.github_bases
           WHERE installation_id=%s AND repository_id=%s""",
        (INSTALLATION, REPOSITORY),
    )
    row = await cursor.fetchone()
    return str(row[0]) if row is not None else None


async def _find(db: psycopg.AsyncConnection, effect: Effect) -> list[tuple[object, ...]]:
    # Look up *both* marker and physical key; a changed key cannot hide an existing object.
    cursor = await db.execute(
        """SELECT action_id,target_key,action_hash,fence,installation_id,repository_id,
                  operation,branch,base_branch,base_sha,commit_sha,artifact_sha256,title,body,
                  receipt_digest FROM fake_provider.github_effects
           WHERE action_id=%s OR target_key=%s OR
            (installation_id,repository_id,operation,branch,base_branch)=(%s,%s,%s,%s,%s)
           LIMIT 2""",
        (
            effect.action_id,
            effect.target_key,
            effect.installation_id,
            effect.repository_id,
            effect.operation,
            effect.branch,
            effect.base_branch,
        ),
    )
    return await cursor.fetchall()


async def inspect_effect(
    db: psycopg.AsyncConnection, effect: Effect, prior: Effect | None, *, preflight: bool = False
) -> ProviderResult | None:
    """None means clear to create only at the serialized, pre-send check."""
    current = await _base(db)
    if current is None:
        return ProviderResult(ProviderState.UNKNOWN)
    rows = await _find(db, effect)
    ambiguous = ProviderResult(ProviderState.AMBIGUOUS)
    blocked = (
        ProviderResult(ProviderState.DEFINITE_FAILURE) if preflight and not rows else ambiguous
    )
    if current != effect.base_sha:
        return blocked
    if prior is not None:
        head = await _find(db, prior)
        if len(head) != 1 or type(head[0][3]) is not int or head[0][3] < 1:
            return blocked
        if head[0] != prior._replace(fence=head[0][3]):
            return blocked
    if not rows:
        return None if preflight else ProviderResult(ProviderState.UNKNOWN)
    if rows == [effect]:
        return ProviderResult(ProviderState.SUCCEEDED, effect.receipt_digest)
    if (
        preflight
        and effect.operation == BRANCH
        and len(rows) == 1
        and rows[0][0] != effect.action_id
    ):
        return ProviderResult(ProviderState.DEFINITE_FAILURE)
    return ambiguous


class _Reader(LocalStore):
    role = "buddy_fake_reader"


class _Observation:
    _credential: LocalStore

    async def check(self) -> None:
        try:
            async with await self._credential.connect() as db:
                await db.execute("SET TRANSACTION READ ONLY")
                cursor = await db.execute(
                    """SELECT current_user, has_table_privilege('fake_provider.github_bases','SELECT'),
                    has_table_privilege('fake_provider.github_effects','SELECT'),
                    has_table_privilege('fake_provider.github_effects','INSERT'),
                    has_table_privilege('fake_provider.github_effects','UPDATE,DELETE'),
                    has_table_privilege('fake_provider.github_bases','INSERT,UPDATE,DELETE')"""
                )
                role = self._credential.role
                if await cursor.fetchone() != (
                    role,
                    True,
                    True,
                    role == "buddy_fake_provider",
                    False,
                    False,
                ):
                    raise RuntimeError("INVALID_GIT_FIXTURE_IDENTITY")
        except psycopg.Error:
            raise RuntimeError("GIT_FIXTURE_UNAVAILABLE") from None

    async def current_base(self, installation_id: str, repository_id: str) -> str | None:
        if (installation_id, repository_id) != (INSTALLATION, REPOSITORY):
            return None
        try:
            async with await self._credential.connect() as db:
                await db.execute("SET TRANSACTION READ ONLY")
                return await _base(db)
        except psycopg.Error:
            # An unreadable base is not a moved or missing base.
            raise ReadUnavailable from None

    async def reconcile(
        self, action: Action, target_key: str, action_hash: str, fence: int
    ) -> ProviderResult:
        try:
            effect, prior = validate(action, target_key, action_hash, fence)
        except ValueError:
            return ProviderResult(ProviderState.AMBIGUOUS)
        try:
            async with await self._credential.connect() as db:
                await db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                observed = await inspect_effect(db, effect, prior)
                return observed or ProviderResult(ProviderState.UNKNOWN)
        except psycopg.Error:
            raise ReadUnavailable from None


def fixture_url(*, worker: str, role: str, variable: str) -> URL:
    password = os.getenv(variable)
    if (
        os.getenv("BUDDY_ENV") not in {"dev", "test"}
        or os.getenv("BUDDY_DB_USER") != worker
        or os.getenv("BUDDY_ENABLE_FAKE_GITHUB") != "1"
        or os.getenv("BUDDY_FAKE_ADAPTERS", "true") != "true"
        or os.getenv("BUDDY_PROTECTED_WRITES", "false") != "false"
        or not password
        or password == os.getenv("BUDDY_DB_PASSWORD")
    ):
        raise RuntimeError("GIT_FIXTURE_DISABLED")
    try:
        port = int(os.getenv("BUDDY_DB_PORT", "5432"))
    except ValueError:
        raise RuntimeError("INVALID_GIT_FIXTURE_PORT") from None
    return URL.create(
        "postgresql+psycopg",
        username=role,
        password=password,
        port=port,
        host=os.getenv("BUDDY_DB_HOST"),
        database=os.getenv("BUDDY_DB_NAME"),
    )


class GitReadback(_Observation):
    def __init__(self, database_url: str | URL):
        self._credential = _Reader.local(database_url)

    @classmethod
    def from_env(cls) -> Self:
        return cls(
            fixture_url(
                worker="buddy_workflow_worker",
                role=_Reader.role,
                variable="BUDDY_LOCAL_FAKE_READER_PASSWORD",
            )
        )
