"""V2 handbook/document + illustrative schema and fixture-semantic verification.
Does NOT run Buddy, Temporal, DB, sandbox, provider, UI or production gates.
"""

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
errors = []


def check(cond, msg):
    if not cond:
        errors.append(msg)


def load(path):
    return json.loads((ROOT / path).read_text())


# Validate project documents, not README files shipped inside dependencies/builds.
generated_dirs = {
    ".git",
    ".venv",
    "node_modules",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "build",
    "dist",
}
docs = sorted(
    p for p in ROOT.rglob("*.md") if not generated_dirs.intersection(p.relative_to(ROOT).parts[:-1])
)
phases = sorted((ROOT / "docs/phases").glob("P*.md"))
expected = [f"P{i:02}" for i in range(15)]
actual = [p.name.split("-")[0] for p in phases]
check(actual == expected, f"Phase mismatch {actual}")
gate_rows = {}
for phase in phases:
    s = phase.read_text()
    pid = phase.name.split("-")[0]
    for section in (
        "## V2 implementation requirements (mandatory)",
        "## Test gate",
        "## Owner walkthrough",
        "## Stop gate",
        "## Codex prompt",
    ):
        check(section in s, f"{phase.name}: missing {section}")
    rows = re.findall(r"^\| (" + pid + r"-T\d{2}) \| ([^|]+) \| ([^|]+) \|$", s, re.M)
    ids = [r[0] for r in rows]
    check(
        len(ids) >= 5 and ids == [f"{pid}-T{i:02}" for i in range(1, len(ids) + 1)],
        f"{pid}: duplicate/missing/noncontiguous gates",
    )
    for gid, case, result in rows:
        check(gid not in gate_rows, f"Duplicate gate {gid}")
        gate_rows[gid] = (case.strip(), result.strip(), str(phase.relative_to(ROOT)))
    check(ids[-1] in s.split("## Codex prompt")[-1], f"{pid}: latest gate not in prompt")
for doc in docs:
    for link in re.findall(r"\]\(([^)]+)\)", doc.read_text()):
        if "://" in link or link.startswith("#"):
            continue
        path = link.split("#")[0]
        if path:
            check((doc.parent / path).exists(), f"{doc.relative_to(ROOT)}: broken link {link}")
# Canonical exact source component inventory and audit closure manifest.
m = load("traceability/requirements.json")
g = load("traceability/gates.json")
check(m["version"] == g["version"] == 2, "Manifest versions")
components = m["components"]
expected_boxes = [
    f"{layer}.{n}"
    for layer, count in enumerate([5, 13, 3, 5, 3, 6, 5], 1)
    for n in range(1, count + 1)
]
check([c["component_id"] for c in components] == expected_boxes, "Source box inventory mismatch")
check(
    {c["component_id"] for c in components if c["status"] == "deferred"} == {"4.5", "6.6"},
    "Deferred source box mismatch",
)
reqs = {}
for c in components:
    check(
        (ROOT / c["architecture_document"]).is_file(),
        "Missing architecture doc " + c["component_id"],
    )
    check(bool(c["requirements"]), "Empty requirement group " + c["component_id"])
    for r in c["requirements"]:
        check(r["id"] not in reqs, "Duplicate requirement " + r["id"])
        reqs[r["id"]] = r
        check(r["status"] == c["status"], "Status mismatch")
for r in m["principles_and_audit_and_extensions"]:
    check(r["id"] not in reqs, "Duplicate requirement " + r["id"])
    reqs[r["id"]] = r
    check((ROOT / r["architecture_document"]).is_file(), "Missing requirement doc " + r["id"])
check(
    {k for k in reqs if re.fullmatch(r"F\d{2}", k)} == {f"F{i:02}" for i in range(1, 15)},
    "Audit F01-F14 mismatch",
)
check(
    {k for k in reqs if re.fullmatch(r"K\d{2}", k)} == {f"K{i:02}" for i in range(1, 7)},
    "Missing principle",
)
check(
    all(reqs[f"F{i:02}"]["status"] == "addressed_in_spec" for i in range(1, 15)),
    "Audit closures inconsistent",
)
reverse: dict[str, set[str]] = {}
for rid, r in reqs.items():
    check(bool(r["statement"]) and bool(r["gates"]), f"Missing text/gates {rid}")
    for gid in r["gates"]:
        check(gid in gate_rows, f"{rid}: unknown gate {gid}")
        reverse.setdefault(gid, set()).add(rid)
gate_manifest = {}
for row in g["gates"]:
    gid = row["id"]
    check(gid not in gate_manifest, "duplicate gate manifest " + gid)
    gate_manifest[gid] = row
    check(gid in gate_rows, f"manifest gate not in phase {gid}")
    if gid in gate_rows:
        check(
            (row["case"], row["expected"], row["phase_document"]) == gate_rows[gid],
            f"Manifest row differs from phase {gid}",
        )
    check(
        set(row["requirements"]) == reverse.get(gid, set()) and bool(row["requirements"]),
        f"Missing reverse link {gid}",
    )
    check(row["phase"] == gid[:3], f"Phase mismatch {gid}")
check(set(gate_manifest) == set(gate_rows), "Gate manifest inventory mismatch")
check(
    {k for k, r in gate_manifest.items() if not r["mandatory"]}
    == {"P08-T06"} | {k for k in gate_rows if k.startswith("P14-")},
    "Optional gates mismatch",
)
catalog = (ROOT / "docs/operations/V2-Test-Checkpoint-Catalog.md").read_text()
for gid, row in gate_manifest.items():
    check(f"make test-gate GATE={gid}" in catalog, f"Missing checkpoint command {gid}")
    check(
        row["case"] in catalog and row["expected"] in catalog,
        f"Missing checkpoint case/evidence {gid}",
    )
closure = (ROOT / "docs/architecture/14-V2-Audit-Closure-and-Requirements.md").read_text()
for rid in reqs:
    check(f"| {rid} |" in closure, f"Missing closure row {rid}")
# Retired contradictory V1 phrases forbidden in current spec (historical audit excluded).
active = [p for p in docs if "reference" not in p.parts]
phrases = [
    "Async relay sends ordered per-stream events",
    "authenticated relay ingestion endpoint",
    "preferably async observer",
    "A test-only wait gate",
    "W->>C: L0 advice request",
    "| task_attempts | tasks/runtime |",
    "| artifacts | runtime/artifacts |",
    "| advice_observations | child_ai or separate Buddy log |",
]
for p in active:
    s = p.read_text()
    for phrase in phrases:
        check(phrase not in s, f"Retired V1 contradiction in {p.relative_to(ROOT)}: {phrase}")
# Require real schema validation for package certification.
try:
    from jsonschema import Draft202012Validator, FormatChecker
except ImportError:
    print(
        "ERROR: install jsonschema in isolated environment; schema checks cannot be skipped for V2 package certification"
    )
    sys.exit(2)
schemas = sorted((ROOT / "contracts").glob("*.schema.json"))
examples = sorted((ROOT / "contracts").glob("*.example.json"))
check(len(schemas) == len(examples), "Unpaired schema/example files")
validated = 0
negative = 0
for schema in schemas:
    example = schema.with_name(schema.name.replace(".schema.", ".example."))
    try:
        sd = json.loads(schema.read_text())
        x = json.loads(example.read_text())
        Draft202012Validator.check_schema(sd)
        val = Draft202012Validator(sd, format_checker=FormatChecker())
        val.validate(x)
        validated += 1
        badcases = [dict(x, unexpected_secret="synthetic-invalid"), dict(x, schema_version=999)]
        name = schema.name
        if name == "experience.schema.json":
            badcases.extend([dict(x, label="not_verified_label"), dict(x, test_passed=False)])
        if name == "advice.schema.json":
            badcases.append(dict(x, mode="L3"))
        if name == "action.schema.json":
            badcases.append(dict(x, payload={"operation": "deploy"}))
        if name == "plan.schema.json":
            badcases.append(dict(x, tasks=[]))
        if name == "feed-pull-request.schema.json":
            badcases.append(dict(x, limit=1000))
        if name == "notification.schema.json":
            badcases.append(dict(x, priority="P2"))
        if name == "verified-outcome.schema.json":
            badcases.extend([dict(x, test_passed=False), dict(x, reused_artifact=True)])
        if name == "catalog-request.schema.json":
            badcases.extend([dict(x, operation="install"), dict(x, expected_sha256=None)])
        if name == "owner-answer.schema.json":
            badcases.append(dict(x, response_kind="decline", choice_id="invalid"))
        for bad in badcases:
            if val.is_valid(bad):
                errors.append(f"{name}: accepted invalid shape/cross-field mutation")
            else:
                negative += 1
    except Exception as exc:
        errors.append(f"{schema.name}: {exc}")
# Execute separate semantic fixture checks (not runtime tests).
run = subprocess.run(
    [sys.executable, "-B", str(ROOT / "scripts/check_semantics.py")], capture_output=True, text=True
)
check(run.returncode == 0, "Reference semantic probes failed: " + run.stdout + " " + run.stderr)
print(f"Markdown files: {len(docs)}")
print(f"Phases: {len(phases)}")
print(
    f"Source boxes: {len(components)}; statuses: {dict(Counter(c['status'] for c in components))}"
)
print(f"Source subrequirements: {sum(len(c['requirements']) for c in components)}")
print(f"Audit fixes: 14; design principles: 6; mapped requirements total: {len(reqs)}")
print(
    f"Gate IDs: {len(gate_rows)}; mandatory: {sum(r['mandatory'] for r in gate_manifest.values())}; optional: {sum(not r['mandatory'] for r in gate_manifest.values())}"
)
print(f"Schema/example pairs validated: {validated}/{len(schemas)}")
print(f"Invalid schema mutations rejected: {negative}")
print(
    run.stdout.strip().splitlines()[-1]
    if run.stdout.strip()
    else "Semantic probes produced no output"
)
for error in errors:
    print("ERROR:", error)
print("PACKAGE CHECK:", "FAIL" if errors else "PASS")
sys.exit(bool(errors))
