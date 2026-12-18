from dataclasses import dataclass
from typing import Literal

type Purpose = Literal["intent_draft", "inbox_summary", "plan", "builder", "reviewer"]
type DataPolicy = Literal["synthetic", "private"]


@dataclass(frozen=True, slots=True)
class Caller:
    role: str
    agent_id: str
    version: str


@dataclass(frozen=True, slots=True)
class Profile:
    id: str
    policies: frozenset[DataPolicy]
    rate_minor: int
    output_version: str = "p02/1"
    handling_rank: int = 1


A = Profile("fake-a", frozenset(("synthetic", "private")), 1, handling_rank=2)
B = Profile("fake-b", frozenset(("synthetic",)), 2)
ROUTES: dict[tuple[Purpose, Caller], tuple[Profile, ...]] = {
    ("intent_draft", Caller("conversation", "conversation", "1")): (A, B),
    ("inbox_summary", Caller("inbox", "inbox", "1")): (A,),
    ("plan", Caller("planner", "planner", "1")): (A,),
    # Sealed fixture tool requests have their own output version, no provider fallback.
    ("builder", Caller("agent", "builder", "builder_v2")): (
        Profile(A.id, frozenset(("synthetic",)), A.rate_minor, "p06/2"),
    ),
    ("reviewer", Caller("agent", "reviewer", "reviewer_v2")): (
        Profile(B.id, frozenset(("synthetic",)), B.rate_minor, "p06/2"),
    ),
    ("intent_draft", Caller("agent", "builder", "1")): (A, B),
    ("intent_draft", Caller("agent", "reviewer", "1")): (B, A),
}


def profiles(purpose: Purpose, caller: Caller, policy: DataPolicy) -> tuple[Profile, ...]:
    route = ROUTES.get((purpose, caller), ())
    if not route or policy not in route[0].policies:
        return ()
    primary = route[0]
    return tuple(
        p
        for p in route
        if policy in p.policies
        and p.output_version == primary.output_version
        and (policy == "synthetic" or p.handling_rank >= primary.handling_rank)
    )
