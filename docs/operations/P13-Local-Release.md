# P13 local release evidence and rollback

A sealed P13 report describes **synthetic local engineering acceptance only**. It is not owner
signoff, a pilot launch, production readiness, or permission for external effects. The report
always records separate owner review pending and deployment not authorized. A test signs and
verifies a fixture-only decision with a throwaway Ed25519 key; no human identity is impersonated.
Optional live GitHub and P14 research stay off. Advisory mode remains L0.

## Full run, not a hosted badge

The pull-request workflow on shared GitHub-hosted runners runs the portable P00–P11 checks
only, not the release target. It does not run untrusted code on the owner's emulator. It cannot
substitute for the actual P12 native/browser runs or P13 infrastructure drills.

On an isolated local test environment, use the pinned Python/uv lock, Node/UI locks, Compose,
Temporal, TLS object-store fixture and named disposable Android emulator. Prepare both UI
package installs with `npm ci` according to their [local guide](P12-Local-Signal-Desk.md).
Use the exact previously approved AVD serial (not an existing emulator or phone), make its
local Expo Go APK available, and preserve disk headroom for the DB, TLS object store and AVD.
Set `BUDDY_NATIVE_ADB_SERIAL` to that emulator and `DOCKER_HOST` to the disposable engine's
local Unix socket. Unset `DOCKER_CONTEXT`. Make the pinned PostgreSQL and Temporal images
and sandbox base available locally in that engine. Optionally give `BUDDY_NATIVE_EVIDENCE`
a separate, already-created directory for synthetic output.

```sh
make bootstrap
export GATE_OUTPUT=evidence/.run/P13-review-001   # must not already exist
make release-prepare
# Independently scan the exact prepared images and reviewed source before running this:
export BUDDY_P13_SECURITY_REPORT=/path/to/matching-independent-scan.json
make release-local
```

The release target checks the fresh version 2 report names the same source and four image
identities before consuming the existing prepared bundle. Only then does it snapshot the
report, execute all 152 mandatory identifiers, and seal those same-run records. Raw
`test-regression` diagnostics must use a different output directory and cannot be sealed.
Release acceptance checks collection/execution/pass counts, no skips, the complete
mapping, exact source hash before and after tests, the real Android observation and no live
optional gate. Any failure or changed source refuses the seal. Local UI-only or historical
checks do not create a P13 seal. Keep the JSON seal, copied report, inventories, and per-gate
records together. A failed run never becomes a seal; use a new bundle for the next run.
It is an evidence manifest, not an external signature.

## Images and inventory

Preparation builds and retains the exact foundation, learner, edge, and sealed calculator
sandbox images in the disposable engine and writes their IDs, source SHA, and inventories to
`candidate.json` and `inventories/`. Scan the image IDs in that manifest, not a fresh rebuild or
mutable tag. P13-T06 independently confirms live gateway and edge IDs, inspects the learner
image, inventories all four images again without editing the prepared bundle, and recreates the
gateway while preserving a committed database goal. The seal also checks the exact sandbox
image ID from the P06 physical acceptance. The inventory containers disable
networking, ambient privileges and writes. Inventory inspection issues no requests to a registry.
Dockerfile bases are pinned by OCI digest; Python dependencies use the uv lock, and UI
dependencies use their own package locks. The CycloneDX documents cover runtime images, not
the separately locked local UI dependency trees. This inventory is not a vulnerability report,
an independently rebuilt bit-for-bit image, or a signed/published image.

The independent scan uses the [T01 report contract](../../tests/p13/test_scan_attestation.py):
schema version 2 adds the prepared `release_source_sha256` and the `sandbox` runtime row to the
older report format. Each runtime row verifies `os_inventory_matches_scanned_image`: scan
the complete prepared image, not just its pinned base, because image layers may install
more packages. Verify the reviewed source, all three locks, all four exact runtime
inventories, and the named Compose PostgreSQL (both services share the pin) and Temporal
images for the same platform. Retain advisory database freshness; do not relabel an older
report for a new build or suppress findings. Stage tags use the unique `local_tag_prefix`
in `candidate.json` plus `-foundation:local`, `-learner:local`, `-edge:local`, and
`-sandbox:local`. Remove only those exact tags from the disposable engine after review.

P13-T06 also includes the real Temporal worker restart and deterministic replay after a
database commit with a lost activity acknowledgement. The gateway recreate does not roll
back a database or replay an external effect. It is not a deployment drill on user data.

## Planned rollback, not DB downgrade

1. Stop admission and disable write/integration/observer flags. Verify still-running protected
   actions and preserve any uncertain effects with their receipt and fence. Never mark them
   failed on the assumption that a connection timeout undid the action.
2. Keep the current PostgreSQL schema, immutable ledger/outboxes/audit, Temporal histories,
   artifact holds/keys, and learner checkpoints. Take and verify a coherent backup first. A
   snapshot rollback must not roll back goal, task, action or delivery metadata.
3. Select a previously reviewed compatible worker/gateway **by immutable image identity**.
   Verify that version against a copy of the live schema and stored Temporal histories before
   any recreate. If schema compatibility is uncertain, keep admission closed and use a reviewed
   forward fix. Do not run an Alembic downgrade, delete a volume, or reset delivery offsets.
4. In the disposable stack first, recreate only compatible services without starting migrations,
   re-run readiness and scoped status checks, and compare goal/receipt hashes, pending outboxes
   and learner cursor. Reconcile unknown effects with trusted readback/manual review before
   considering new writes. Begin any separately approved pilot read-only with constrained scope.
5. Record the exact tested source and images, checks not run, measured recovery and load limits,
   and the owner's separate decision. No public push, deployment or flag change is implicit.

See [scaling and staged deployment](Scaling-Deployment.md) for admission caps and topology.
