from collections.abc import Mapping, Sequence, Set
from types import MappingProxyType

# Only these exact synthetic criteria have registered semantics.
FIXTURE_CRITERIA: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "Review the scoped repository": ("manifest_present", "artifact_hash_verified"),
        "manifest_present": ("manifest_present",),
        "artifact_hash_verified": ("artifact_hash_verified",),
        "tests_pass": ("tests_pass",),
    }
)


def fixture_goal_error(
    intent: str,
    target: str | None,
    criteria: Sequence[str],
    *,
    targets: Set[str],
    allow_isolated_goals: bool,
) -> str | None:
    if intent != "review_repository":
        return "GOAL_INTENT_UNSUPPORTED"
    if target is None or target.casefold() not in targets:
        return "GOAL_TARGET_UNAVAILABLE"
    if (
        not criteria
        or any(criterion not in FIXTURE_CRITERIA for criterion in criteria)
        or ("tests_pass" in criteria and tuple(criteria) != ("tests_pass",))
    ):
        return "GOAL_CRITERIA_UNSUPPORTED"
    if "tests_pass" in criteria and not allow_isolated_goals:
        return "GOAL_RUNTIME_UNAVAILABLE"
    return None
