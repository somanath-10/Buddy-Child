"""Deterministic local retrieval. Only versioned references leave for planning."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, Field
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.conversation.schemas import StrictDTO
from buddy.memory.repository import MemoryRepository
from buddy.memory.schemas import Fact, safe_text
from common.actor import Actor


class ContextQuery(StrictDTO):
    query: Annotated[str, Field(min_length=1, max_length=512), AfterValidator(safe_text)]
    limit: Annotated[int, Field(ge=1, le=16)] = 8
    byte_budget: Annotated[int, Field(ge=2, le=32_768)] = 8192
    token_budget: Annotated[int, Field(ge=2, le=32_768)] = 8192
    goal_id: UUID | None = None


class Segment(StrictDTO):
    ref: str
    source_ref: UUID
    topic: str
    content: str
    role: Literal["preference", "evidence"]
    confidence: Literal["owner_confirmed", "unverified"]


class Context(StrictDTO):
    items: list[Segment]
    bytes_used: int
    needs_clarification: bool
    question: Literal["Review conflicting project instructions before planning."] | None


@dataclass(frozen=True, slots=True)
class PlanningContext:
    refs: tuple[str, ...]
    needs_clarification: bool
    digest: str


def terms(value: str) -> set[str]:
    return set(re.findall(r"\w+", value.casefold()))


def violates_constraint(fact: Fact, constraints: Mapping[str, object]) -> bool:
    if fact.topic not in constraints:
        return False
    value = constraints[fact.topic]
    expected = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
    return expected != fact.content


def assemble(
    scoped_facts: list[Fact], request: ContextQuery, constraints: Mapping[str, object]
) -> Context:
    # No query, popularity, stale record or budget can hide conflicting instructions.
    # An untrusted disagreement is shadowed, not a veto over an owner's work.
    clarify = False
    candidates: list[tuple[bool, int, float, UUID, Fact]] = []
    query = terms(request.query)
    for fact in scoped_facts:
        confirmed = fact.kind == "instruction"
        if confirmed and (
            fact.stale_reason == "conflict"
            or (fact.stale_reason is None and violates_constraint(fact, constraints))
        ):
            clarify = True
            continue
        if fact.stale_reason is not None:
            continue
        score = len(query & terms(fact.topic + " " + fact.content))
        if confirmed or score:
            candidates.append((not confirmed, -score, -fact.created_at.timestamp(), fact.id, fact))

    # Budget the entire UTF-8 serialized segment array, including JSON escapes and
    # citations. One byte per token is a conservative upper bound for byte BPE.
    used = 2
    budget = min(request.byte_budget, request.token_budget)
    items: list[Segment] = []
    for untrusted, _, _, _, fact in sorted(candidates):
        segment = Segment(
            ref=f"{fact.id}:{fact.version}",
            source_ref=fact.source_ref,
            topic=fact.topic,
            content=fact.content,
            role="evidence" if untrusted else "preference",
            confidence="unverified" if untrusted else "owner_confirmed",
        )
        cost = len(segment.model_dump_json().encode()) + int(bool(items))
        if used + cost > budget:
            continue
        items.append(segment)
        used += cost
        if len(items) == request.limit:
            break
    return Context(
        items=items,
        bytes_used=used,
        needs_clarification=clarify,
        question="Review conflicting project instructions before planning." if clarify else None,
    )


async def planning_context(
    connection: AsyncConnection,
    actor_id: UUID,
    project_id: UUID,
    query: str,
    constraints: Mapping[str, object],
) -> PlanningContext:
    """Call inside the binding transaction. Never put raw content in workflow history."""
    memory = await MemoryRepository.scoped(connection, Actor(actor_id), project_id, lock=True)
    facts = await memory.current()
    snapshot = assemble(facts, ContextQuery(query=query), constraints)
    # Bind even out-of-budget and contradictory instructions, so changing one
    # invalidates an outstanding clarification even when selected refs stay equal.
    instructions = [
        f"{f.id}:{f.version}"
        for f in facts
        if f.kind == "instruction" and f.stale_reason != "expired"
    ]
    refs = tuple(item.ref for item in snapshot.items)
    digest = hashlib.sha256(
        json.dumps(
            [
                str(actor_id),
                str(project_id),
                refs,
                instructions,
                constraints,
                snapshot.needs_clarification,
            ],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return PlanningContext(refs, snapshot.needs_clarification, digest)
