import ast
from collections.abc import Mapping, Set
from pathlib import Path

import pytest
from conftest import ROOT

ISOLATED = ("agent_runtime", "child_ai", "sandbox")
TRUSTED_PREFIXES = (
    "executor",
    "fixture_launcher",
    "integrations",
    "buddy.policy",
    "buddy.identity",
    "buddy.inbox",
    "buddy.audit",
    "buddy.conversation",
    "buddy.goals",
    "buddy.plans",
    "buddy.tasks",
    "buddy.capability_registry",
    "buddy.model_gateway",
    "buddy.workflows",
    "buddy.notifier",
    "buddy.owner_decisions",
    "buddy.verification",
    "buddy.learning_boundary",
    "buddy.shadow_observer",
    "buddy.artifact_service",
    "buddy.context",
    "buddy.memory",
    "buddy.secrets",
    "buddy.local_migrate",
    "buddy.module_events.postgres",
    "buddy.gateway",
    "common.database",
)
DATABASE_OR_REFLECTION_IMPORTS = ("psycopg", "psycopg2", "sqlalchemy", "alembic", "importlib")


def under(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == prefix or name.startswith(f"{prefix}.") for prefix in prefixes)


def imports(path: Path, module: str) -> set[str]:
    result: set[str] = set()
    package = (module if path.name == "__init__.py" else module.rpartition(".")[0]).split(".")
    for node in ast.walk(ast.parse(path.read_text())):
        match node:
            case ast.Import():
                result.update(alias.name for alias in node.names)
            case ast.ImportFrom():
                module_parts = package[: len(package) + 1 - node.level] if node.level else []
                base = ".".join([*module_parts, *([node.module] if node.module else [])])
                result.add(base)
                result.update(f"{base}.{alias.name}" for alias in node.names)
            case ast.Call(func=ast.Name(id="__import__")):
                result.add("importlib")
    return result


def authority_violations(graph: Mapping[str, Set[str]]) -> set[tuple[str, str]]:
    violations = set()
    for source in graph:
        if not under(source, ISOLATED):
            continue
        pending = list(graph[source])
        visited = set()
        while pending:
            dependency = pending.pop()
            if dependency in visited:
                continue
            visited.add(dependency)
            # Learner storage may use its own driver; it receives no Buddy DB settings.
            forbidden = TRUSTED_PREFIXES + (
                ("importlib",) if under(source, ("child_ai",)) else DATABASE_OR_REFLECTION_IMPORTS
            )
            if under(source, ("agent_runtime", "sandbox")):
                forbidden += ("subprocess", "socket", "ctypes", "docker")
            if under(dependency, forbidden):
                violations.add((source, dependency))
            pieces = dependency.split(".")
            for count in range(1, len(pieces) + 1):
                pending.extend(graph.get(".".join(pieces[:count]), ()))
    return violations


@pytest.mark.gate("P00-T03")
@pytest.mark.security
@pytest.mark.unit
def test_p00_t03_import_boundaries(record_property):
    source = ROOT / "src"
    graph = {}
    for path in source.rglob("*.py"):
        relative = path.relative_to(source).with_suffix("")
        parts = relative.parts[:-1] if relative.name == "__init__" else relative.parts
        module = ".".join(parts)
        graph[module] = imports(path, module)
    assert not authority_violations(graph)
    for module, deps in graph.items():
        if under(module, ("common",)):
            assert not any(
                under(dep, ("buddy", *ISOLATED, "executor", "integrations", "fixture_launcher"))
                for dep in deps
            )
    # Exercise negative rules while these later deployables are absent.
    synthetic_graph = {
        "agent_runtime.runner": {"common.fixture"},
        "common.fixture": {"integrations.write"},
        "child_ai.advice": {"buddy.policy", "common.database"},
        "sandbox.worker": {"psycopg"},
        "agent_runtime.host_probe": {"fixture_launcher", "socket"},
    }
    assert authority_violations(synthetic_graph) == {
        ("agent_runtime.runner", "integrations.write"),
        ("child_ai.advice", "buddy.policy"),
        ("child_ai.advice", "common.database"),
        ("sandbox.worker", "psycopg"),
        ("agent_runtime.host_probe", "fixture_launcher"),
        ("agent_runtime.host_probe", "socket"),
    }
    record_property("synthetic_forbidden_edges_detected", 6)


@pytest.mark.gate("P00-T07")
@pytest.mark.security
@pytest.mark.unit
def test_p00_t07_authoritative_owner_matrix(record_property):
    document = ROOT / "docs" / "architecture" / "11-Authority-Data-and-Action-Contracts.md"
    matrix = (
        document.read_text()
        .split("## 1. Owner and command matrix", 1)[1]
        .split("Define immutable audit", 1)[0]
    )
    owners = {}
    for row in matrix.splitlines()[3:]:
        if not row.startswith("| ") or row.startswith("|---"):
            continue
        family, owner, _ = (column.strip() for column in row.strip("|").split("|"))
        assert family not in owners
        owners[family] = owner
    assert len(owners) == 22
    assert owners["workflow execution history, timer/signals, Activity state"] == "Temporal"
    assert owners["workflow start/signal command outboxes"] == "Workflow bridge"
    assert owners["tasks / dependencies / task attempts"] == "Tasks"
    statements = [
        str(path.relative_to(ROOT / "src"))
        for path in (ROOT / "src").rglob("*.py")
        if "workflow_bridge.command_outbox" in path.read_text()
    ]
    assert statements == ["buddy/module_events/postgres.py"]
    record_property("record_families_in_doc_11", len(owners))
    record_property("outbox_repository_modules", len(statements))
