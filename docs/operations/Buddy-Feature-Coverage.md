# Buddy feature coverage

This inventory maps the [architecture](../architecture/01-HLD.md) and
[requirement matrix](../architecture/14-V2-Audit-Closure-and-Requirements.md) to source and the
recorded runtime evidence. The matrix specifies 40 source boxes, 121 source
subrequirements and 30 additional entries; "specified" in the matrix is not a runtime pass.
This inventory is a source and evidence review, not a new test run.

**Historical baseline:** [P00–P12 passed locally](../../PHASE-LEDGER.md). The recorded P13 cumulative
run passed **151 of 152 mandatory checkpoints**: 140/140 through P12 and 11/12 in P13.
[P13-T01](../../evidence/P13/P13-T01.json) failed on unresolved severe runtime-image
advisories. No deployment or release seal. P14 has not started. The later
[production-hardening report](../../evidence/Buddy-Production-Hardening-GATE.md) covers the
web goal finder, typed Android draft flow, model capacity recovery, and exact-image release checks.
It reports a focused P13 rerun, not a replacement cumulative run.

**How to read the evidence:** *Actual local* means real software or infrastructure ran
against disposable data. *Simulated* means an external provider, identity or behavior was a
closed fixture, even if the surrounding workflow ran for real. *Not run* means no claim is
made. A single test can support more than one checkpoint; checkpoint and test counts differ.

## Design to implementation

| Phase and design surface | Implemented or exercised | Boundary, negative case, or gap |
|---|---|---|
| **P00** Foundation, ownership and checks ([gate](../../evidence/P00-GATE.md)) | FastAPI gateway, PostgreSQL/Alembic, loopback edge, independent live/ready, redacted errors, immutable-version setup, module ports and `scripts/run_gates.py`. | Stopped database affects readiness, not liveness; unauthorized DB roles/import directions and skipped or unknown checkpoint selections do not pass. No hosted CI or pilot at this stage. |
| **P01** Identity and inbox ([gate](../../evidence/P01-GATE.md)) | `buddy/identity`, `buddy/inbox`, `integrations/ingress`: scoped actor/project, synthetic signed webhook, email and messaging normalization, explicit review/dismiss and replay dedup on actual PostgreSQL. | Signed intake is data, not authority. Invalid signatures, foreign scope and conflicted revisions fail closed. No live mailbox, messaging or generic attachment download; fixture bearer is not a production identity provider. |
| **P02** Conversation and model routing ([gate](../../evidence/P02-GATE.md)) | `buddy/conversation`, `buddy/model_gateway` and inbox suggestions: versioned draft/clarify; source-bound accept-to-draft; deterministic profiles, bounded fallback, atomic token/cost reservations. | Ambiguity, stale edits, malformed output, forbidden profiles and over-budget calls cannot execute. No live model quality, cost or vendor behavior measured. |
| **P03** Goal commit, DAG and capabilities ([gate](../../evidence/P03-GATE.md)) | `buddy/goals`, `plans`, `tasks`, `capability_registry`: explicit idempotent commit freezes the exact draft; project-bound revisions, DAG validation and trusted task/strategy pins are atomic. | Invalid graphs, disallowed criteria/capabilities and wrong scope are rejected. No automatic owner intent or arbitrary tool discovery. |
| **P04** Durable supervision ([gate](../../evidence/P04-GATE.md)) | `buddy/workflows`, `owner_decisions`, `module_events`: actual local Temporal plus PostgreSQL; durable outbox, run binding, question/answer/expiry, cancellation, retries, replan/replay and status recovery. | Duplicate/early signals, lost worker or ACK, stale fences and dropped volatile hints do not create new effects. Unverified finalization goes to review, not success. |
| **P05** Policy and protected executor ([gate](../../evidence/P05-GATE.md)) | `buddy/policy`, `executor`: separate identities, exact action payload/hash/approval, current consent and proof checks, physical target claim, fenced receipts and bounded reconciliation against a fake provider. | Expired, revoked, changed, foreign and disabled requests do not dispatch; uncertainty is retained and cannot be blindly resent. No public execute endpoint. |
| **P06** Isolated task and read catalog ([gate](../../evidence/P06-GATE.md)) | `agent_runtime`, `fixture_launcher`, `integrations/catalogs`: real Docker execution of the sealed arithmetic Builder/Reviewer fixture; baseline/post-test proof, independent replay, bounded tool/catalog lookup. | Reviewer is read-only; runner has no host mounts, network, Docker socket, DB or provider secrets. No arbitrary shell, dynamic catalog installation, real package resolution or general repository optimization. |
| **P07** Context, memory and artifacts ([gate](../../evidence/P07-GATE.md)) | `buddy/context`, `memory`, `artifact_service`, `secrets` and scoped Git adapters: lexical facts with provenance, real loopback TLS MinIO, application AES-256-GCM, exact scoped links and versioned-key restore; closed repository/issue reads. | Conflicting/untrusted memory does not become instructions. Cross-project, missing key, tampered bytes and altered digest are denied; hold/link constraints protect evidence. This is not a production KMS, server-side SSE, a live issue integration or general secret detection. |
| **P08** Branch plus PR and verified outcomes ([gate](../../evidence/P08-GATE.md)) | `integrations/github`, `executor`, `buddy/verification`: two separate approvals, exact Git object hashes for the sealed fixture, recoverable synthetic branch and PR receipts, one task outcome per eligible selection. | No force, merge, deploy, issue mutation or deletes. Reused/unsupported evidence adds no eligible trial; denial of PR can leave a verified branch and PARTIAL. The [optional live GitHub check](../../evidence/P08/P08-T06.json) was **not run**. |
| **P09** Durable verified experience ([gate](../../evidence/P09-GATE.md)) | `buddy/learning_boundary`, `child_ai/ingestion`, `child_ai/store.py`: scrubbed outbox and outcome in one transaction; independent DB and authenticated bounded pull; exact ACK, dedup, corrections, tombstones and encrypted archive/tail replay. | Missing/gapped/conflicting or forbidden scopes never advance the learner cursor; restored learner cannot regress Buddy's ACK. The 1,000-event check is a synthetic smoke. The archive floor retains original operational event rows; physical deletion and production retention policy are not proven. |
| **P10** Statistics and L0 advice ([gate](../../evidence/P10-GATE.md)) | `child_ai/engine`, snapshot and advice services, `buddy/shadow_observer`: Beta estimates, exact version/stream watermarks, post-commit availability and an isolated async observer. Equal-input actual local Temporal runs compared prompts, budget, schedule, routes, plans and approvals across six observer modes. | Thin, stale, invalid or incompatible data abstains; late availability cannot be scored prospectively. Advice cannot change operational decisions. No production training or causal success claim. |
| **P11** Offline evaluation and review ([gate](../../evidence/P11-GATE.md)) | `child_ai/evaluation`, `child_ai/release_registry.py`: pinned chronological/grouped synthetic datasets, exact successor proof, reproducible paired metrics/drift, reviewed candidate digest, kill switch and scoped rollback. | Weak, drifted or incompatible candidates cannot replace a validated shadow snapshot. The synthetic holdout confidence interval crosses zero; it is not evidence of superiority, live quality or trust promotion. L0 remains locked. |
| **P12** Owner interface and notifications ([gate](../../evidence/P12-GATE.md)) | `apps/web-console`, Expo `apps/mobile-app`, `buddy/notifier`: actual Chromium and Android emulator; scoped real fixture API, inbox-to-draft-to-commit, timeline, artifacts, review, cancel/unknown, priority/read/reconnect. Device secure storage for the fixture token. | Voice is a simulated transcript with editable read-back, never approval. Separate authenticated exact approval and priority question; a link, notification reply or read cannot authorize. Fake phone push/messaging only, no microphone, real speech, iOS or physical phone evidence. |
| **P13** Hardening, pressure and recovery ([gate](../../evidence/P13-GATE.md)) | `infrastructure/observability`, `infrastructure/backup`, `tests/p13`: actual local edge/TLS, scoped audits, OTel metrics/rules, process interruption, capped load, fresh restore and [full synthetic E2E](../../evidence/P13/P13-T07.json). | Container advisory gate **blocked** despite 11 functional checkpoints passing. No continuous monitoring or rendered Grafana, private/public deployment, production TLS/identity/KMS/Temporal HA, hosted CI proof, or release acceptance. |
| **P14** Optional research ([specification](../phases/P14-Research-Extensions.md)) | **Not started.** A separate offline research package and guarded experiment designs are specified only. | Requires accepted P13 and separate owner authorization. Bandits, supervised/continual research, L1–L3, Researcher, Comms and optional tool adapters are not available. |

## Strongest end-to-end evidence

- [P13-T07](../../evidence/P13/P13-T07.json) exercised the real local gateway, exact
  branch and PR approvals with **two simulated effects**, verified TLS artifact read,
  Temporal replay and learner cursor advancement with separate L0 observations. It
  proves the chain works together on the sealed fixture, not on arbitrary repositories.
- [P13-T05](../../evidence/P13/P13-T05.json), [T09](../../evidence/P13/P13-T09.json) and
  [T10](../../evidence/P13/P13-T10.json) share one coordinated drill: named PostgreSQL WAL
  cut, exact Temporal history, four encrypted artifacts, learner ACK/cursor 4 and zero
  fake-action redispatches. The recorded simulated cut-to-loss interval was 0.808 s and
  restore-to-verification 4.072 s; these are not production RPO/RTO guarantees.
- The [capacity results](P13-Local-Capacity.md) test 50 bounded local manifest-only
  workflows and separately at most four simultaneous Docker sandboxes. They do not
  establish 50 simultaneous sandboxes, 10,000 users, sustained peak or multi-host capacity.
- [P13-T08](../../evidence/P13/P13-T08.json) and individual phase evidence cover negative
  authority paths. Passing those tests does not waive [P13-T01](../../evidence/P13/P13-T01.json).

## What is still needed

1. Rebuild or replace the exact affected images using reviewed patched bases, scan the
   rebuilt inventories, rerun runtime compatibility plus the full cumulative gate, and
   obtain a separate release decision. The [scan evidence](../../evidence/P13-SECURITY-SCAN-CURRENT.json)
   records findings, not confirmed exploitability for every package/advisory pair.
2. Keep external integrations and protected live writes off. Production identity, secret
   rotation/custody, live provider scopes, privacy/retention policies, sustained load,
   recovery and operating procedures each need their own authorized pilot and evidence.
3. Do not treat the unrun live checks, untested device targets or deferred research as
   complete. No plan, test result, notification, learner release or repository spec grants
   that authorization.
