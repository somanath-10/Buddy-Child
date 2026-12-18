from collections.abc import Mapping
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
