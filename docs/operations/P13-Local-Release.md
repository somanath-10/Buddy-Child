# P13 local release evidence and rollback

A sealed P13 report describes **synthetic local engineering acceptance only**. It is not owner
signoff, a pilot launch, production readiness, or permission for external effects. The report
always records separate owner review pending and deployment not authorized. A test signs and
verifies a fixture-only decision with a throwaway Ed25519 key; no human identity is impersonated.
Optional live GitHub and P14 research stay off. Advisory mode remains L0.

## Full run, not a hosted badge

The pull-request workflow on shared GitHub-hosted runners runs the portable P00–P11 checks
and locked portable client checks, not the release target. It does not run untrusted code
on the owner's emulator. Client unit tests and bundles cannot substitute for the actual
P12 native/browser runs or P13 infrastructure drills.

On an isolated local test environment, use the pinned Python/uv lock, Node/UI locks, Compose,
Temporal, TLS object-store fixture and named disposable Android emulator. Prepare both UI
package installs with `npm ci` according to their [local guide](P12-Local-Signal-Desk.md).
Use the exact previously approved AVD serial (not an existing emulator or phone), make its
local Expo Go APK available, and preserve disk headroom for the DB, TLS object store and AVD.
Set `BUDDY_NATIVE_ADB_SERIAL` to that emulator and `DOCKER_HOST` to the disposable engine's
local Unix socket. Unset `DOCKER_CONTEXT`. Make the pinned sandbox base available locally in
that engine; the PostgreSQL and Temporal images are built from their pinned official bases. Optionally give `BUDDY_NATIVE_EVIDENCE`
a separate, already-created directory for synthetic output.

```sh
make bootstrap
export GATE_OUTPUT=evidence/.run/P13-review-001   # must not already exist
make release-prepare
# Independently scan the exact prepared images and reviewed source before running this:
export BUDDY_P13_SECURITY_REPORT=/path/to/matching-independent-scan.json
make release-local
```

The release target checks the fresh version 2 report names the same source and six image
identities before consuming the existing prepared bundle. Only then does it snapshot the
report, execute all 152 mandatory identifiers, and seal those same-run records. Raw
`test-regression` diagnostics must use a different output directory and cannot be sealed.
Release acceptance checks collection/execution/pass counts, no skips, the complete
mapping, exact source hash before and after tests, the real Android observation and no live
optional gate. Any failure or changed source refuses the seal. Local UI-only or historical
checks do not create a P13 seal. Keep the JSON seal, copied report, inventories, and per-gate
records together. A failed run never becomes a seal; use a new bundle for the next run.
It is an evidence manifest, not an external signature.

Each gate record also names the Git commit (`source_commit`), whether every release input
matched it (`source_tree_clean`), and the `BUDDY_FAKE_ADAPTERS`, `BUDDY_PROTECTED_WRITES`
and `BUDDY_LEARNER_L0` switches actually set for the run. `make release-local` refuses to
start on an uncommitted or modified tree, and the seal names the single commit it covers.

## Optional offline fixture signature verification

A detached fixture signature is **additional provenance**, not a release gate, scanner
attestation, owner approval or permission to deploy. It does not create missing evidence or
prove that an untrusted signer ran the tests. The verifier never loads a private key, creates
a signature, contacts a trust service or takes its trusted public key from the candidate.
Provide a known test signer's raw 32-byte Ed25519 **public** key independently, as
64 lowercase hex digits. The detached signature is 128 lowercase hex digits.

```sh
.venv/bin/python scripts/seal_release.py "$GATE_OUTPUT" \
  --trusted-fixture-key-hex "$TRUSTED_FIXTURE_PUBLIC_KEY_HEX" \
  --fixture-signature-hex "$DETACHED_FIXTURE_SIGNATURE_HEX"
```

This read-only mode reconstructs the normal P13 evidence against the current checkout, checks
that its exact serialized bytes equal `release-evidence.json`, and verifies the signature on
the ASCII domain `buddy/p13/local-evidence/v1`, one zero byte, then those exact file bytes.
It cannot sign or verify historical P12 evidence in this mode. Local regression tests use
fresh throwaway keys and synthetic records only. No production signer, key custody, rotation,
revocation or build identity is established here; those require separate approval.
Who holds a release signing key is an open owner decision. Until it is made, signing stays
this optional offline step and the seal is not required to carry a signature.

## Images and inventory

Preparation builds and retains the exact foundation, learner, edge, sealed calculator
sandbox, database and Temporal images in the disposable engine and writes their IDs, source SHA, and inventories to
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
inventories, and the locally patched PostgreSQL (both database services share it) and
Temporal images for the same platform. Those two rows live under `supporting_images`,
name the same exact image IDs as `candidate.json`, and must match the tested images. Retain advisory database freshness; do not relabel an older
report for a new build or suppress findings. Stage tags use the unique `local_tag_prefix`
in `candidate.json` plus `-foundation:local`, `-learner:local`, `-edge:local`,
`-sandbox:local`, `-database:local` and `-temporal:local`. Remove only those exact tags from the disposable engine after review.

P13-T06 also includes the real Temporal worker restart and deterministic replay after a
database commit with a lost activity acknowledgement. The gateway recreate does not roll
back a database or replay an external effect. It is not a deployment drill on user data.

## Alpine images and older database data

Every image is built on Alpine and applies Alpine's security rebuilds during the build. The
sandbox is built offline, so it removes unused packages instead, including its shell and
package manager. Rebuild the images when a scan reports a new advisory; use
`docker build --no-cache` if the engine still has an older update layer.

PostgreSQL data made by the earlier Debian image must be exported and imported: the two
systems sort text differently, which can silently break existing indexes. The database image
refuses such a directory with exit code 78 and changes nothing. Export with the image that
made the data (`postgres:16.15-bookworm`), then import into an empty volume.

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

Credentials reach the local services as environment variables from `scripts/local_env.py`;
the owner keeps this for local use only, and any pilot must first supply every secret as a
read-only mounted file instead.

See [scaling and staged deployment](Scaling-Deployment.md) for admission caps and topology.

### Optional private TLS for learner clients

The learner pull client can be configured with `CHILD_FEED_TLS_CA_FILE`, and
the shadow observer with `BUDDY_ADVICE_TLS_CA_FILE`. Each value is an absolute
path to a readable, explicitly trusted CA PEM **inside that client process**.
When set, the client requires TLS 1.2 or later and verifies the configured
service hostname/IP against the certificate's subjectAltName (the legacy
subject common name is never used). It trusts only the specified CA;
a wrong hostname, untrusted chain, or invalid CA fails closed rather than
falling back to HTTP. A TLS trust or protocol failure is reported as such (the
shadow observer records it as `INVALID`, not as an `UNAVAILABLE` learner outage). The existing bearer token, signed response, and nonce
validation still apply. Each link has two separate secrets: the bearer token sent in
requests, and a response-signing key that never leaves the two endpoints
(`BUDDY_LEARNING_SIGNING_KEY`/`CHILD_FEED_SIGNING_KEY` for the feed,
`CHILD_ADVICE_SIGNING_KEY`/`BUDDY_ADVICE_SIGNING_KEY` for advice). `scripts/local_env.py`
generates both and adds a missing signing key to an existing credential file; rotating
either value requires restarting both endpoints of that link together.

The standard local fixture does not set these options and continues to use
private HTTP. For a separate reviewed environment, configure the actual
internal services to present certificates for the fixed service names before
enabling client TLS; clients use their configured ports. Do not enable these
variables alone against an HTTP listener. The local integration tests use
generated disposable certificates and verify both trusted connections and
rejection of wrong CA and hostname, without sending HTTP after a TLS failure.

This is an opt-in client capability, not proof of encrypted deployed traffic,
mutual TLS, or credential rotation. Review trust and certificate provisioning,
health checks, overlap/rotation and rollback before production use. Client
contexts are loaded at startup; changing a CA file requires a controlled
restart and recheck. Do not store production certificates or keys in Git.

The two listeners can serve TLS themselves. The learning feed reads
`CHILD_FEED_TLS_CERT_FILE` and `CHILD_FEED_TLS_KEY_FILE`; child advice reads
`CHILD_ADVICE_TLS_CERT_FILE` and `CHILD_ADVICE_TLS_KEY_FILE`. Set both values of a pair,
in a Compose override that also mounts the files read-only into that container, to their
absolute paths, or set neither: a half-set pair stops the service. The certificates must
name `learning-feed` and `child-advice`. Their health checks then connect over TLS and
accept only the configured certificate, so the feed check sends its token only to that
certificate. Enable a listener before its client CA setting, and disable in reverse.
