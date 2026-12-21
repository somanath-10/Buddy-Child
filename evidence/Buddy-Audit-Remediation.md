# Buddy local audit remediation · 18 December 2026

Baseline: Git main `1ab1b25`, hosted portable run [50240779072](https://github.com/somanath-10/Buddy-Child/actions/runs/50240779072) passed. This is evidence for the new local work against the attached master audit, not a P13 seal. The existing product remains a synthetic fixture; no live integrations or deployment are part of this work.

| Finding | Verification and disposition |
| --- | --- |
| BUD-001 | Release blocked: the local portable green run is not a fresh independent scan and full gate on one immutable, exact image set. Keep the existing P13 release process. |
| BUD-002 | Deliberate fixture boundary, not a broken adapter: live model, speech, Git and delivery qualification require separate scope and credentials. |
| BUD-003 | Reproduced: ordinary exponent overflow parsed as an infinity. Shared finite-number check added; focused regression evidence below. |
| BUD-004 | Reproduced at the source boundary: each direct draft POST previously generated a new model scope. Fixed locally: migration 0019 adds a scoped claim before inference. Matching retries recover the same draft without a second model call; conflicting or unresolved claims fail closed. Web and mobile reuse the key for an unchanged retry in the active form/session. Unkeyed legacy requests retain prior behavior; no promise across app reload. |
| BUD-005 | Confirmed scope limitation: money cap is per request scope inside a project, not cumulative across project/actor/provider windows. Existing pending reservation and unknown-charge accounting remains intact. Set explicit quota policy before live billing; no invented quota. |
| BUD-006 | Confirmed partial lifecycle, not blanket absence: inbox visibility expires; artifact routine respects holds/links; physical inbox/conversation deletion and operational retention policy remain open. No data was purged. |
| BUD-007 | Confirmed client boundary gap. Hardened the client boundary locally: mobile applies decoded body limits and route checks, and both clients bind the verified approval preview and acknowledgements to the correct action. Whole-web schema coverage remains open. |
| BUD-008 | Confirmed mobile first-page/clarification limitation. Leave paging and workflow parity for a separate tested UX batch; retain separate explicit goal commit and approvals. |
| BUD-009 | Confirmed local mobile client kept a cached session after the typed identity denial. Fixed locally: definite identity denial expires the displayed and saved mobile session; ordinary project denial and temporary unavailability do not. Real OIDC/step-up remains separate. |
| BUD-010 | Confirmed that the measured cap is local, not distributed: the API rate limiter is per process and the local capacity proof is not a production SLO. |
| BUD-011 | Operator-published shadow snapshots and bounded complete-prefix archive behavior are intentional. Automated build/refresh and segmented long-horizon archive work remains open; advice stays L0. |
| BUD-012 | Confirmed private network HTTP on learner paths. Authenticated encrypted service transport and rotation remain deployment hardening, not disabled to make local fixtures pass. |
| BUD-013 | The release manifest is not signed. That is a remaining production trust requirement; do not reinterpret proof of local checks as a signature. |
| BUD-014 | Current readiness is intentionally database-only; Compose status is not capability-level evidence. Goal/learner health disclosure remains an enhancement. |
| BUD-015 | The uploaded audit predates confirmed hosted P00–P11 success for the baseline; new work still needs its own tests. Native, fresh exact-image P13, and production proof remain separate. |

## Local test evidence

- BUD-003: before the fix, two exponent overflow regression cases failed to reject; after the fix, the experience-contract and policy modules passed 27 tests without skips.
- BUD-004 receipt semantics and rollback are described in the [conversation guide](../docs/operations/P02-Local-Conversation.md). Never delete or recycle an unresolved claim to force a repeat of model work.

- BUD-004: 16 scoped conversation/model/backend checks passed, including same-key concurrence, project scope, a lost response, an aborted write after model return and unchanged old-client behavior. The direct Chromium test discards the first successful response and retries the same key to recover the original draft.
- BUD-007/009: web typecheck/build and four action-boundary checks passed; a Python-to-TypeScript check used the real backend serializers for all three action variants. All 15 focused mobile tests and the offline Android bundle passed. No native Android session, iOS, or real credential flow was exercised.
- P12 non-Android: 11 passed in 61.96 seconds; one native case deselected. Six additional diagnostics passed against disposable PostgreSQL (draft key permissions, service boundaries, and the synthetic owner-to-learner workflow); these are not P13 acceptance.
- P00–P11 cumulative: **412 passed**, 68 deselected, in 623.12 seconds; **128/128 mandatory checkpoints passed**, with no failures or skips (exit 0). Final Ruff, mypy, package and diff checks passed.

No changes were committed or pushed. Do not enable the keyed client behavior on an old database without first applying the additive migration using a reviewed local upgrade. Do not drop the receipt table on rollback: preserving an uncertain claim prevents duplicate model work. The existing running demo and its database were not modified by these tests.

## Second local batch

| Finding | Local change and direct evidence | Production or other work still open |
| --- | --- | --- |
| BUD-005 | Optional per-project ceiling uses the existing database admission lock and includes pending and uncertain charges. Existing per-scope limits still apply. The 27-test scoped budget/conversation regression passed. | Choose a quota policy, measurement window and paid-provider controls before using real billing; this does not choose them. |
| BUD-006 | Added read-only, bounded, scope-specific artifact-retention preview. It uses the cleanup eligibility rules and excludes held or linked evidence. All five artifact tests passed. | No automated purge, inbox/conversation data deletion, hold-release policy or backup-retention policy. |
| BUD-008 | Added scoped mobile paging, versioned saved-draft edits, and separate owner question actions. All 22 mobile unit tests and the offline Android build passed. | The existing native end-to-end voice/typed smoke passed; it does not cover every new paging or draft-edit path, TalkBack, or iOS. |
| BUD-010 | Migration 0020 adds an index for the existing active-goal admission predicate without changing the cap. Disposable PostgreSQL selected it on a 4,000-row fixture and returned the same count before, after and on rollback. Browser reads now honor the gateway's retry delay without replaying writes; five web checks passed. | No distributed quota, production sustained-load SLA or live migration. The existing edge shares a pre-authentication peer bucket. |
| BUD-011 | Added read-only shadow freshness CLI for explicitly named streams, reporting active reviewed provenance, expiration and lag. Five scoped PostgreSQL/registry/snapshot tests passed. | No automatic enrollment, building or activation of snapshots, or segmented archive rollover. L0 advice still has no operating authority. |
| BUD-012 | Added opt-in private-CA TLS to both authenticated learner clients. Two loopback tests passed, including wrong CA and hostname rejection without sending a request. | The current fixture remains unchanged. Production service certificates, internal TLS provisioning/rotation, and any mTLS policy require separate review. |
| BUD-013 | Added a read-only verifier for an optional detached fixture signature over the exact seal. Five evidence tests covered normal sealing, tampering, wrong signer and domain. | No actual evidence bundle was signed. Independent production signer identity, custody and owner signoff are not established. |
| BUD-014 | Added local launcher readiness summary, keeping DB-only `/health/ready` unchanged. Ten launcher tests passed; five real fixture dependency checks passed and two learner checks were reported as unchecked, not healthy. | Overall workflow health, queue lag/lease observability and production alert delivery require separate validation. |

BUD-001 and BUD-002 remain separate: the current project has not passed a fresh same-input P13 release run with an exact independently scanned bundle, and the local fixture does not use live providers. No need to change this to exercise local workflows. BUD-007's web approval boundary is checked, but comprehensive response schemas across every web view remain open. BUD-009's local session fix does not add real identity or step-up authentication.

BUD-015 native evidence: the first Android attempt exposed an outdated P05 fixture schema, and the next attempt exposed a tap on a not-yet-available review control. The test now migrates only the disposable database to head, verifies keyed draft POSTs, and waits for enabled controls. The unchanged mobile app passed the final real Expo/native fixture run in **143.20 seconds**. The test exercised simulated read-back, keyed draft preparation, separate commit, the exact approve/revoke flow, and typed draft preparation/discard without any executor effects. No personal device was targeted. No user data was purged, no live credentials or service settings were used, and the existing running demo and its persistent database were not upgraded. The new migrations were exercised only in disposable test databases.

## Final verification of the local changes

| Check | Result |
| --- | --- |
| Lint, Python typecheck, package validation, workflow lint, and whitespace | Passed |
| P00–P11 cumulative regression | **420 passed**; **128/128 mandatory checkpoints passed**; zero failed or skipped. Another 71 tests outside this selection were deselected. |
| P12 non-Android | **11 passed**; the native case was deliberately selected separately. |
| P12 Android native end-to-end | **1 passed** on a fresh disposable emulator. |
| P13 focused local diagnostics | **25 passed**, covering local real HTTP/Temporal/Docker/model pressure, database admission, launcher/readiness, release evidence, defensive boundaries, and the synthetic pilot. This was not an exact-candidate P13 release run. |
| Mobile | **22 tests passed**; TypeScript and offline Android bundle passed. |
| Web | **5 tests passed**; Vite production build passed. |

The release blocker and each remaining operational or product requirement are shown above. The local fixture neither qualifies live integrations and identity nor proves production scale. No commits, push, or deployment were performed.
