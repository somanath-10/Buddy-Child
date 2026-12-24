# P07 scoped memory and encrypted artifacts

P07 adds versioned local facts and instructions, scoped lexical context, controlled synthetic repository/issue reads, and encrypted artifacts. It does not enable a live repository, cloud object store, real model provider, issue mutation, or deployment.

[OpenAPI snapshot](P07-OpenAPI.json) · [Artifact contract](../../contracts/artifact.schema.json) · [Artifact link contract](../../contracts/artifact-link.schema.json) · [Migration ownership](../../migrations/buddy/OWNERSHIP.md)

## Owner verification

1. Use the two synthetic owners and projects from the [local fixture walkthrough](P01-Local-Access-and-Inbox.md). Owner A can use `GET/POST /api/v1/projects/{project_id}/facts` to create and read scoped facts or documents. Confirm an instruction explicitly with `POST /facts/instructions`. Versioned replacement or deletion requires the current version. Owner B must not see A's records or context.
2. Call `POST /api/v1/projects/{project_id}/context` with a bounded query. Confirmed instructions retain provenance; an untrusted note or issue is data, not an instruction. Conflicting approved instructions require clarification. Expired data does not rank, and memory cannot change a committed goal's scope.
3. Use the scoped synthetic `/api/v1/projects/{project_id}/source/tree`, `/source/blob`, or `/issues` reads (`/source/tree` defaults to the sealed fixture commit; `/source/blob` requires `commit_sha` and a safe fixture path). Only configured fixture project/repository/commit bindings are allowed. The issues worker writes untrusted Inbox records only; there is no public issue mutation or automatic goal commitment.
4. Scope artifact listing to a goal via `GET /api/v1/goals/{goal_id}/artifacts?project_id=…`. Read metadata or download with the matching project at `GET /api/v1/artifacts/{artifact_id}` or `/download`. No bucket listing or caller-chosen raw storage key is exposed. A different owner is denied, and a mismatched digest or missing key cannot return content.
5. Run `make test-phase PHASE=P07` and `make test-regression THROUGH=P07`. The storage test uses an isolated loopback HTTPS MinIO fixture with its own trusted certificate, short-lived separate credentials, and managed-version fixture keys. It checks actual AES-GCM ciphertext in the object store and restores verified bytes in a separate disposable store. This is application-level authenticated encryption, not a claim of MinIO server-side SSE or production KMS readiness. The real gateway test receives a reader-only storage credential. Project ACLs are enforced by the application; the fixture's MinIO policies separate object read and write, not projects.

The normal application does not implicitly connect to object storage. Tests inject the verified local backend explicitly. Retention preserves evidence needed by open approvals, unresolved actions or audit records. An artifact is readable for 30 days; after that it stays readable only while an audit or verification hold or an evidence link (goal, task, attempt, outcome or action) keeps it, which the owner chose so that kept evidence never becomes unreadable (migration 0034). An artifact with neither, such as an unheld catalog record, becomes unreadable at its deadline as before. A hold cannot be added after the deadline to an artifact that nothing keeps, so it cannot make an expired artifact readable again. Expired fact text is excluded from context; the bounded owner cleanup clears retained text at its deadline and keeps version metadata and audit history. No recurring job cleans memory facts or artifacts; the owner keeps that cleanup manual until production retention windows are set. Stop only disposable services; protect genuine records and versioned keys in any reviewed backup or restore.

The staged-object sweep uses a 15-minute grace for the bounded local backend. A very late object write cannot attach to or become downloadable from a tombstoned record. A production backend still needs a lifecycle sweep for any bytes that arrive after that grace. The Linux CI fixture build is pinned to this [MinIO release's source](https://github.com/minio/minio/releases/tag/RELEASE.2025-10-15T17-29-55Z).

## Preview artifact cleanup without changing anything

Trusted worker code can call `await buddy.artifact_service.retention.preview(engine, scope,
mode="fixture_simulated", limit=50)` in the disposable fixture. Use the current authenticated
owner scope and the backend mode configured for that fixture. No object-store client or
storage credentials are needed. The report is not exposed as a public endpoint.

The report counts only stale staged uploads (the existing 15-minute grace), expired ready
artifacts, and already-deleting rows in the first eligible page. Held artifacts and those
with evidence links are excluded, and stay readable. It returns no IDs, keys, digests or content. The page
size must be 1–100; `has_more` means more candidates were visible, **not** that the
counts describe the entire project. The read-only transaction neither claims rows nor
advances a cursor. Repeating it on unchanged data returns the same page. It is a snapshot
of eligibility, not authorization to purge: a hold, concurrent cleanup or change in
ownership can alter what a later sweep can do.

To reproduce with synthetic fixtures only, run
`.venv/bin/pytest --require-no-skips -q tests/p07/test_artifacts.py` with the isolated
local test Docker engine configured. This preview adds no schedule, deletion policy,
endpoint or migration. Backup retention, hold release authority and production retention
windows still need owner approval.

## Automatic erasure of expired inbox text

The owner approved automatic cleanup of expired inbox and conversation text on
22 December 2026. The `retention` service in the `workflow` profile runs
`buddy.retention.worker` hourly. **This erasure is permanent.** The first start also erases
text that expired earlier.

- It clears inbox message text, sender display names and suggestion summaries once
  `retain_until` has passed. It keeps identifiers, digests, versions and audit history.
- It does not touch memory facts or artifacts.
- It never touches conversations. They are erased only when someone asks, as below.

`python -m buddy.retention.worker --once` runs one sweep and prints counts only. `--check`
verifies the role without erasing anything. Stop the `retention` service to pause cleanup.

### Erase test conversations

After testing, erase all conversation messages and uncommitted drafts, in every project:

~~~sh
python -m buddy.retention.worker --erase-conversations
~~~

That only counts them. Add `--apply` to erase the text **permanently**. Drafts that became
goals are kept, along with IDs and audit history. The command counts again at the end and exits
with an error if any text is left, for example because a row was in use. Text added to a draft
afterwards is counted and erased by the next run.
