"""Historical synthetic planner and separate opt-in sealed-fixture runtime profiles."""

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Literal

from common import runtime_fixture as fixture

REGISTRY_MANIFEST_ID = "registry_v1"
STRATEGY_CATALOG_VERSION = 1
# Planning metadata only. This pins the fixture base used in the local Dockerfile,
# NOT a runnable agent image or authorization to launch a sandbox.
FIXTURE_BASE_DIGEST = "4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2"


class CapabilityRejected(ValueError):
    pass


@dataclass(frozen=True, slots=True, kw_only=True)
class Capability:
    role: Literal["Builder", "Reviewer", "Researcher", "Comms"]
    agent_id: Literal["builder", "reviewer", "researcher", "comms"]
    agent_version: str
    task_types: frozenset[str]
    strategies: frozenset[str]
    allowed_tool_ids: frozenset[str]
    risk_class: Literal["low", "medium", "high"]
    max_timeout_seconds: int
    max_turns: int
    cpu_millis: int
    memory_mib: int
    enabled: bool = True
    read_only: bool = True
    agent_major_version: int = 1
    strategy_version: int = 1
    selector_version: int = 1
    verification_rule_version: int = 1
    complexity: Literal["low", "medium", "high"] = "medium"
    capability_version: int = 1
    tool_manifest_version: int = 1
    input_contract_id: str = "run_spec_v2"
    output_contract_id: str = "run_result_v2"
    image_digest: str = FIXTURE_BASE_DIGEST


REGISTRY = MappingProxyType(
    {
        "builder.inspect": Capability(
            role="Builder",
            agent_id="builder",
            agent_version="builder_v1",
            task_types=frozenset({"repository_review"}),
            strategies=frozenset({"inspect_first"}),
            allowed_tool_ids=frozenset({"read_file"}),
            risk_class="low",
            max_timeout_seconds=300,
            max_turns=5,
            cpu_millis=1000,
            memory_mib=512,
        ),
        "builder.patch": Capability(
            role="Builder",
            agent_id="builder",
            agent_version="builder_v1",
            task_types=frozenset({"backend_optimization", "patch_preparation"}),
            strategies=frozenset({"baseline_first"}),
            allowed_tool_ids=frozenset({"read_file", "apply_patch"}),
            risk_class="medium",
            max_timeout_seconds=300,
            max_turns=10,
            cpu_millis=1000,
            memory_mib=512,
            read_only=False,
        ),
        "builder.test": Capability(
            role="Builder",
            agent_id="builder",
            agent_version="builder_v1",
            task_types=frozenset({"regression_test"}),
            strategies=frozenset({"test_first"}),
            allowed_tool_ids=frozenset({"run_fixture_tests"}),
            risk_class="low",
            max_timeout_seconds=300,
            max_turns=5,
            cpu_millis=1000,
            memory_mib=512,
        ),
        "reviewer.verify": Capability(
            role="Reviewer",
            agent_id="reviewer",
            agent_version="reviewer_v1",
            task_types=frozenset({"regression_test"}),
            strategies=frozenset({"test_first"}),
            allowed_tool_ids=frozenset({"read_file", "run_fixture_tests"}),
            risk_class="low",
            max_timeout_seconds=120,
            max_turns=5,
            cpu_millis=500,
            memory_mib=256,
        ),
        "researcher.read": Capability(
            role="Researcher",
            agent_id="researcher",
            agent_version="researcher_v1",
            task_types=frozenset(),
            strategies=frozenset(),
            allowed_tool_ids=frozenset(),
            risk_class="high",
            enabled=False,
            max_timeout_seconds=0,
            max_turns=0,
            cpu_millis=0,
            memory_mib=0,
        ),
        "comms.send": Capability(
            role="Comms",
            agent_id="comms",
            agent_version="comms_v1",
            task_types=frozenset(),
            strategies=frozenset(),
            allowed_tool_ids=frozenset(),
            risk_class="high",
            enabled=False,
            max_timeout_seconds=0,
            max_turns=0,
            cpu_millis=0,
            memory_mib=0,
        ),
    }
)


# New manifest, never a reinterpretation of registry_v1. The pinned base digest
# is coupled to the actual local image ID by the trusted launcher at claim time.
RUNTIME_REGISTRY = MappingProxyType(
    {
        key: replace(
            REGISTRY[key],
            agent_version=f"{REGISTRY[key].agent_id}_v2",
            task_types=frozenset({task}),
            allowed_tool_ids=frozenset(tools),
            max_timeout_seconds=fixture.TIMEOUT_SECONDS,
            max_turns=len(tools),
            cpu_millis=fixture.CPU_MILLIS,
            memory_mib=fixture.MEMORY_MIB,
            agent_major_version=2,
            verification_rule_version=2,
            capability_version=2,
            tool_manifest_version=2,
        )
        for key, task, tools in (
            ("builder.patch", "backend_optimization", fixture.BUILDER_TOOLS),
            ("reviewer.verify", "regression_test", fixture.REVIEWER_TOOLS),
        )
    }
)


def select_capability(
    capability_id: str,
    task_type: str,
    strategy_proposal: str,
    timeout_seconds: int,
    *,
    registry_manifest_id: str = REGISTRY_MANIFEST_ID,
    strategy_catalog_version: int = STRATEGY_CATALOG_VERSION,
    write_requested: bool = False,
    agent_version: str | None = None,
    requested_turns: int | None = None,
    requested_tool_ids: frozenset[str] = frozenset(),
) -> Capability:
    if (
        registry_manifest_id not in (REGISTRY_MANIFEST_ID, fixture.REGISTRY_ID)
        or type(strategy_catalog_version) is not int
        or strategy_catalog_version != STRATEGY_CATALOG_VERSION
    ):
        raise CapabilityRejected("PLAN_VERSION_MISMATCH")
    manifest = REGISTRY if registry_manifest_id == REGISTRY_MANIFEST_ID else RUNTIME_REGISTRY
    capability = manifest.get(capability_id)
    if (
        capability is None
        or not capability.enabled
        or task_type not in capability.task_types
        or strategy_proposal not in capability.strategies
        or type(timeout_seconds) is not int
        or not 1 <= timeout_seconds <= capability.max_timeout_seconds
        or type(write_requested) is not bool
        or (write_requested and capability.read_only)
        or (agent_version is not None and agent_version != capability.agent_version)
        or (
            requested_turns is not None
            and (
                type(requested_turns) is not int or not 1 <= requested_turns <= capability.max_turns
            )
        )
        or not isinstance(requested_tool_ids, frozenset)
        or not requested_tool_ids.issubset(capability.allowed_tool_ids)
    ):
        raise CapabilityRejected("PLAN_CAPABILITY_MISMATCH")
    return capability
