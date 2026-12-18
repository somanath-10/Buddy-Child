"""A closed synthetic evidence format. No file, tool, or repository access."""

from dataclasses import asdict
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from buddy.plans.validation import (
    PlanContext,
    StrategySelection,
    TaskProposal,
    canonical_json,
)

# Immutable fixture input; a future storage-backed runner needs real commit pins.
MANIFEST = b'{"fixture":"repository-review","version":1}'
PIN = sha256(MANIFEST).hexdigest()


class FixtureEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    manifest: bytes
    digest: str


def fake_output() -> dict[str, object]:
    return {"version": 1, "manifest": MANIFEST, "digest": sha256(MANIFEST).hexdigest()}


def fixture_preimage(
    output: object,
    task: TaskProposal,
    selection: StrategySelection,
    context: PlanContext,
    draft_digest: str,
    dependencies: dict[str, str],
) -> bytes | None:
    """Canonical verified provenance bytes, not the manifest or its digest string."""
    try:
        evidence = FixtureEvidence.model_validate(output)
    except ValidationError:
        return None
    if set(task.depends_on) != dependencies.keys() or evidence.manifest != MANIFEST:
        return None
    if evidence.digest != sha256(evidence.manifest).hexdigest() or evidence.digest != PIN:
        return None
    # P03's trusted validator also pins the exact comparison, evidence ref, unit and value.
    for criterion in task.success_criteria:
        if criterion.predicate_id == "manifest_present":
            if task.capability_id != "builder.inspect" or task.input_refs != [context.target_ref]:
                return None
        elif criterion.predicate_id == "artifact_hash_verified":
            if (
                task.capability_id != "reviewer.verify"
                or task.input_refs != ["manifest_ref"]
                or not dependencies
            ):
                return None
        else:
            return None
    # Revision-specific IDs are not inputs to the artifact. Every other pin,
    # including upstream evidence, must match exactly for reuse.
    pins = asdict(selection)
    del pins["selection_id"], pins["logical_work_id"]
    binding = {
        "scope": context.scope_digest,
        "draft": draft_digest,
        "input": PIN,
        "registry": context.registry_manifest_id,
        "catalog": context.strategy_catalog_version,
        "criteria": context.criteria_version,
        "selection": pins,
        "task": task.model_dump(mode="json"),
        "dependencies": dependencies,
        "schema": evidence.version,
        "manifest_hash": evidence.digest,
    }
    return canonical_json(binding).encode()


def verify_fixture(
    output: object,
    task: TaskProposal,
    selection: StrategySelection,
    context: PlanContext,
    draft_digest: str,
    dependencies: dict[str, str],
) -> str | None:
    content = fixture_preimage(output, task, selection, context, draft_digest, dependencies)
    return sha256(content).hexdigest() if content is not None else None
