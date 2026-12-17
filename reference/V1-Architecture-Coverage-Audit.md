# Buddy + child-ai — independent architecture coverage audit
**Audited artifact:** Buddy_Child_AI_Engineering_Pack.zip (saved revision 0)
**Audit date:** 17 December 2026
**Scope:** supplied target architecture diagram and the actual ZIP contents. This is a design/specification audit, not a runtime security or performance audit. The original author did not provide implementation source.

## Executive verdict
**All seven major layers and all 40 top-level labeled boxes are represented or explicitly acknowledged. No major subsystem is entirely omitted. However, the ZIP is NOT a complete behavior-for-behavior specification of the diagram.** Some boxes are represented only by partial workflows or narrower adapters. Several decisions remain ambiguous, and a few parts of the proposed design conflict with the original diagram or other package documents. It is safe to start P00 after reviewing ADRs, but I would not treat the full pack as a frozen specification for autonomous implementation of all phases until the corrections below have been incorporated.

Manual assessment (not an automated coverage percentage): 26 boxes adequately specified at the planned-design level, 12 partially specified (details/workflows/coverage gaps), 2 explicitly deferred/research. This counts the data-ownership table as one box and does not double-count four named agents inside Capability Registry. Deferred L1–L3 and disabled Researcher/Comms are intentional features of the source, not omissions. “Covered” means the component has a meaningful implementation path and gate, not code exists or tests passed.

## 1. Actual package validation (rerun against freshly materialized saved ZIP)
- SHA-256: 88e4ff5b1db4b528a6a069b89eaea4d99ba214f460b21f91dd7cc54cdb65fd68 (matches the delivered archive).
- ZIP CRC and safe extraction: pass; 49 entries, 37 Markdown files (1,325 lines), 15 phase guides, 10 JSON files (5 schema/example pairs), one image, one Python package checker.
- Source diagram SHA-256: 3e87121c7b346dffdcc3c81bb05969c54317310f928dbebfb9509ebf12ad9c5b. Re-opened and inspected the image.
- Ran python scripts/check_package.py from extracted package: PASS; 96 unique gate identifiers, five valid schema/example pairs, 14 rejected syntax mutations. These are documented test requirements, not executed acceptance tests.
- Independently expanded shorthand test references in docs/architecture/08-Requirements-Traceability.md: 81 distinct referenced IDs; zero invalid references. Fifteen valid test IDs not referenced by that matrix (not necessarily defects, since some are additional requirements). Existence of test IDs does not verify the tests actually cover the mapped behavior.
- Read design and operational documentation, separate phase instructions, contracts/examples and validation checker; compared the package with the diagram's labels and detailed sub-bullets. This is the same byte-identical handbook created earlier, not an unverified later version.
- No backend, UI, infrastructure implementation, actual migration, runtime sandbox, real provider, or real learner exists in the ZIP. No runtime tests were run.

## 2. Box-by-box coverage matrix
Legend: COVERED = meaningful design/workflow + phase gate; PARTIAL = represented but source requirement or behavior inadequately specified; DEFERRED = explicitly optional or outside current target. These classifications are audit judgments, not measured completion.

| ID | Source diagram box | Existing design/phase evidence | Status | Assessment |
|---|---|---|---|---|
| 1.1 | Phone App (voice, commands, approvals) | P12 steps 3–4, T03–T05 | COVERED | voice transcript/read-back, confirm draft, separate exact approvals |
| 1.2 | Web Console (view, control) | P12 steps 1–3; T01–T02,T04–T05 | COVERED | view/control, state/evidence/cancel/approval |
| 1.3 | Edge Proxy | P01 step 3; T04; P13 T01 | COVERED | TLS/routing/headers/limits planned |
| 1.4 | Gateway | P01 steps 1–4; T01–T04 | COVERED | caller identity, validation, signature, limits |
| 1.5 | Untrusted Senders (email, messaging, webhooks) | P01 steps 4–5,T03,T05; P02 T03 | PARTIAL | generic webhook implemented in plan; explicit email and messaging ingress adapters/fixtures lacking; data-only rule is present |
| 2.1 | Conversation & Voice | P02 steps 1–6,T01–T03; P12 T03 | COVERED | voice/dialogue/routing/read-back/confidence/context |
| 2.2 | Goals & Tasks | P03 steps 1,5,6,T03–T04 | COVERED | decide/commit, structured intent, owner words retained |
| 2.3 | Context & Memory | P07 steps 1–3,6–7,T01–T03,T06; LLD Memory contract | COVERED | scoped instructions/facts/context, provenance, excludes secrets; precedence rules should be refined |
| 2.4 | Inbox (owner review and accept as task) | P01 step 5,T06; 05-Data-Contracts public routes; P02 T03 | PARTIAL | suggestion/dismiss only; missing accepted suggestion -> draft -> explicit commit -> task provenance and dedup |
| 2.5 | Notifier (priority owner questions, phone and messaging, updates) | P12 step 5,T06; notification_outbox | PARTIAL | durable updates and pending-approval push present; priority queue, questions beyond approvals, messaging channel contract and tests absent |
| 2.6 | GoalWorkflow (nine stages) | P03–P08; HLD sequence; LLD; recipes A–D | PARTIAL | all stages named; generic durable owner-question response and replan semantics incomplete (section 3) |
| 2.7 | Capability Registry (Builder active, Reviewer read-only, Researcher/Comms off) | P03 step 4,T05; P06 T01–T02; LLD | COVERED | version, tools/contracts, risk, limits, flags; disabled agents must remain off |
| 2.8 | Durable Workflow (runs/steps, leases, timers, retry, expiry, recovery, one state owner) | P04 steps 1–7,T01–T06; P06 T05; LLD | COVERED | Temporal history, activity attempts, recover, signals, fences; see data-ownership clarification |
| 2.9 | Module Interaction (sync direct, async non-durable events, durable DB) | 08-Traceability row; P04/P09 | PARTIAL | direct calls and durable outboxes clear; no concrete non-durable module-event interface, classification or loss/restart behavior gate |
| 2.10 | Model Gateway (purpose AND agent, budgets, fallbacks, timeout, usage) | P02 steps 3–5,T04–T06; LLD Model Gateway | PARTIAL | purpose-centric route; agent/version and role-specific provider routing/budget keys not explicit |
| 2.11 | Policy (normalize/hash, allow/deny/needs approval, binding) | P05 steps 1–3,T01–T04; LLD | COVERED | all source responsibilities explicitly present, pending implementation |
| 2.12 | Executor (revalidate, ledger, reconcile unknown, only protected writes) | P05 steps 4–7,T04–T07; P08 T02–T04 | COVERED | strong design for authorization and uncertain effects; ledger hash field and pseudocode branches need tightening |
| 2.13 | Learning Boundary | P09 steps 1–3,5,T01–T05 | COVERED | scrubbed allowlisted events, durable outbox, corrections, async delivery, no raw data/secrets |
| 3.1 | Agent Runner | P06 steps 1,3,T05; P04 T05 | COVERED | claim/fence, heartbeat, cancellation, cleanup |
| 3.2 | Execution Sandbox (per-task) | P06 steps 2–6,T01–T06 | COVERED | separate workspace, restricted resource/network, timeout/cleanup; runtime proof not yet available |
| 3.3 | Egress Proxy | P06 step 5,T04; P07 T04 | COVERED | default deny and typed read broker, not a general proxy |
| 4.1 | Model Providers (multiple for different purposes) | P02 steps 3,5,T05; model gateway | PARTIAL | interface and routing/fallback specified but no mandatory distinct provider-adapter pair/profile test; live tests optional |
| 4.2 | Speech & Push Services | P12 steps 4–5,T03,T06 | COVERED | fake-first speech/push adapters; real service needs owner opt-in |
| 4.3 | Code Hosting (source, issues, pull requests) | P07 step 5,T04; P08 T01–T06 | PARTIAL | read source and publish branch/PR covered; issue list/read and issue handling missing |
| 4.4 | Package & Tool Registries (read-only or controlled) | P06 steps 4–5,T04; threat S11 | PARTIAL | local package mirror/fixture and internal tool registry exist in plan; external controlled package/tool catalog contracts, versions and positive integration gate missing |
| 4.5 | Tool Integrations (optional standard protocol adapters, deferred) | P14 step 5,T05; HLD exclusions | DEFERRED | correct: no automatic MCP/tool activation |
| 5.1 | Data Ownership & Operational Truth (one owner per record) | 05-Data-Contracts; LLD; AGENTS | PARTIAL | broad ownership mapped, but task_attempts tasks/runtime, artifacts runtime/artifacts and advice_observations alternative owner contradict single authoritative owner; some referenced authoritative outcomes missing table |
| 5.2 | Secrets (secure credential store) | P05 T07; P07 step 3,T03; P13 T01 | COVERED | dedicated secret adapter and scoped credentials/rotation planned |
| 5.3 | Artifact Storage (encrypted, scoped; task/action links; retention) | P07 steps 4,7,T05–T06; HLD NFR; schema artifacts | PARTIAL | integrity/ACL/retention strong; action linkage missing in rows, no explicit encryption/key config + fail-closed gate |
| 6.1 | Ingestion (PULL events at least once, unique ID and offset, dedup/replay) | P09 steps 3–6; ADR A08; recipes E | PARTIAL | at-least-once, dedup/cursor/replay present; transport inconsistent: pull spec vs push relay, P09 permits either |
| 6.2 | Learning Engine (learn, predict/score, replay/snapshot) | P10 steps 1–4,T01–T03; learning design; P11 | COVERED | statistical learner and optional advanced research; must fix data lineage before training |
| 6.3 | Learner Store (transactional state and cursor) | P09 T02–T06; P10 T02–T03 | COVERED | separate DB, transactional event/contribution/cursor, corrections/rebuild |
| 6.4 | Read-only Advice API (rank/abstain, timeout, circuit breaker) | P10 steps 5–6,T04–T05; advice contracts | COVERED | schema/timeout/abstain; strengthen precise L0 call path |
| 6.5 | Trust Ladder (L0 shadow, L1–L3 deferred, never authority) | P10 T06; P11 T01,T04–T05 | COVERED | correct L0 log-only; L1–L3 explicitly not implemented, faithful |
| 6.6 | Developmental Blueprint (grounding, memory, structure mapping; not part of Buddy) | P14 optional; P14 T01–T05 | DEFERRED | correct research isolation; no claim of biological cognition |
| 7.1 | Observability | P13 step 2,T02 | COVERED | traces, metrics, logs, alerts |
| 7.2 | Audit & Safety | P05/T01–T07; P13 T01,T03; threat S12; runbook | COVERED | audit, flags, kill switch, in-flight reconciliation |
| 7.3 | Delivery Pipeline | P00 T01–T02; P13 T06 | COVERED | tests, release/replay gates, reproducible build |
| 7.4 | Deployment | P13 T04,T06; Scaling-Deployment | COVERED | single-server start, measured scale, approval gate |
| 7.5 | Backup & Recovery (DB, learner, artifacts, keys, RPO/RTO) | P13 step 5,T05; runbook | COVERED | restore drills, key checks, proposed measured RPO/RTO |

Counts by layer: Access (4 covered, 1 partial); Core (8 covered, 5 partial); Runtime (3 covered); External (1 covered, 3 partial, 1 deferred); Data (1 covered, 2 partial); Learner (4 covered, 1 partial, 1 deferred); Cross-cutting (5 covered). Total 26 covered, 12 partial, 2 deferred.

## 3. Workflow-by-workflow audit
### GoalWorkflow nine stages
| Stage from diagram | Existing coverage | Remaining design work |
|---|---|---|
| 1 Plan goals | P02/P03 structured draft and plan | specify question/clarification path when incomplete |
| 2 Decompose into tasks | P03 plan contract and DAG | record selected strategy provenance |
| 3 Validate plan | P03 T01–T02,T06 | always enforce goal scope, pin predicate semantics |
| 4 Select capabilities/agents | P03 T05, P06 | pin per-agent model route |
| 5 Arrange dependencies | P03 DAG and ready-set | clarify optional dependency semantics, replan and completed artifact reuse |
| 6 Coordinate execution | P04, P06, P08 | plan revisions and goal concurrency conflict policy, task completion tied to evidence |
| 7 Retry bounded, same action | P04 T03, P05 T04–T06, P08 T03 | executable branch table for definite failure, uncertain result, deny, expiry |
| 8 Human decision when needed | P04 T04 fake signal; P05 action approval | **generic owner question/response workflow not fully defined** |
| 9 Verify completion | P04 T01/T05, P08 T05; P09 outcome | authoritative outcome/verification contract and provenance linkage |

### Other flows
| Flow | Verdict | Evidence / missing |
|---|---|---|
| Authenticated input -> explicit goal commit | covered | P01–P03 |
| External webhook -> inbox only | covered | P01–P02 |
| Email/message -> summary -> owner accepts -> task | partial | explicit channels and suggestion conversion |
| Goal -> work -> waiting for owner -> resume | partial | approval wait done; generic context/choice request incomplete |
| Isolated Builder -> independent Reviewer -> evidence | covered | P06–P07 |
| External protected action -> exact approval -> executor -> receipt/reconciliation | covered in design | P05/P08; strengthen branch handling |
| Worker crash -> resume/lease fence -> no duplicate effect | covered | P04/P06 |
| Scoped repository source -> patch -> branch -> approved PR | covered in design | P07/P08; no issue operations |
| Verified experience -> outbox -> ingest -> dedup -> correction -> replay | partial | P09; canonical pull transport and exact experience provenance unresolved |
| Learner advice -> L0 observation -> independent Buddy decision | covered principle, path needs clarification | P10/P11 and Learning Design prohibit influence, HLD sequence uses synchronous W->C and P10 says “preferably async” |
| Owner notification -> authenticated review -> durable reply | partial | priority and nonapproval questions missing |
| Cancel after branch effect -> partial status / reconciliation | covered | P08 T04; P12 T05 |
| Release and restore -> reconcile -> enable | covered | P13/runbook; no actual restore run |

## 4. Remediation backlog (before treating as complete)
These are proposed documentation changes and additional gate requirements, not automatically applied source changes. The ZIP has not been modified.

### HIGH — correctness / architecture fidelity
| ID | Exact problem and evidence | Required correction | Phase(s) / proposed new verification |
|---|---|---|---|
| F01 | P01 step 5 and T06 explicitly stop at suggestion; POST /inbox/{id}/review can dismiss/prepare only; no source-to-task lineage | add suggestion state machine NEW/SUMMARIZED/SUGGESTED/ACCEPTED/DISMISSED; explicit owner acceptance creates a scoped intent draft, NOT execution; existing commit route creates goal/tasks; persist source ref and accept idempotency/version; keep external data untrusted | P01,P02,P03,P12; duplicate/decline/foreign-project accept; only explicit commit starts one workflow |
| F02 | P04 only test-only wait gate, P05 real action approval; no generic OwnerQuestion entity or durable question answer route | distinct typed OwnerDecisionRequest (clarification/choice/review), question ID/version/scope/deadline, authenticated answer/decline -> durable signal -> resume same workflow/revalidate plan; answers do not authorize protected writes | P04,P12; restart while waiting; early/duplicate answer; expiry/cancel; scope modification requires new plan/approval |
| F03 | Source ingestion explicitly pull; A08 says pull relay, Learning Design and recipe E push, P09 step 4 offers both | decide pull for faithful implementation: read-only sanitized feed by stream/cursor with bounded batch; child-ai pulls at least once, transactional cursor; optional authenticated delivery ACK metadata only; no Buddy write access. Update HLD/LLD/ADR/P09/recipes and runbook consistently | P09; poll duplicate/gap/offline/ACK-lost and deny unauthorized query/read; no second delivery mechanism in v1 |
| F04 | 05-Data-Contracts gives task_attempts tasks/runtime, artifacts runtime/artifacts, advice_observations child_ai OR separate Buddy log. Source says one owner. Outcome/verification entity referenced by P09/recipe E but lacks owned table definition | assign exactly one writer each: Tasks owns task_attempts, Runtime reports results/lease records via contract; Artifact service owns artifact metadata; Verification owns immutable verified_outcomes; Buddy shadow observer owns observations; child-ai owns learner state; add resource roles/ACL, FK and permitted cross-module command matrix | P00,P03–P10; architecture test DB grant separation, stale attempts, wrong writer denied; outcome/outbox atomic same DB |
| F05 | Experience schema contains strategy_id and selector_version; plan example/schema and task/attempt contracts do not specify trusted selected-strategy record or exact label source; learning could silently learn manufactured labels | add versioned strategy catalog, selected strategy and selector version to committed task attempt provenance, record verified outcome ID and grain (one effective outcome per defined logical task/strategy), evidence/rule version, correction revision and durable outbox uniqueness by outcome/event kind; derive sanitized event only from authoritative record | P03,P06,P08,P09,P10; repeat/replan/duplicate/failing test verify correct event and counts; no agent-provided label |
| F06 | HLD sequence W->C before work + P10 “preferably async” vs Learning Design strict L0 no planner influence | make async shadow observation mandatory, separate observer process/port; bind sanitized pre-decision context, as-of timestamp/version/watermark to observation; no synchronous planner dependency; late advice diagnostic only; update diagrams/LLD/phase | P10,P11; compare same deterministic plan/actions with learner fast/slow/off/bad advice; no extra production workflow wait or changed budget |
| F07 | recipe C simplified unconditional durable wait/execute after propose; no explicit DENY/ALLOW/expiry branches; LLD terminal cancellation can explicitly report unknown while P05 forbids false cancellation | explicit branch transition table: DENY no execute; NEEDS_APPROVAL wait matching current approval; ALLOW only permitted nonprotected ops; expired/revoked no dispatch; UNKNOWN stays uncertain/manual review; external effect completed -> PARTIAL on cancellation as appropriate; verify terminal criteria | P04,P05,P08; denial, expiry, late/duplicate approval, unknown+cancel, mixed required/optional tasks |

### MEDIUM — missing component details / integration fidelity
| ID | Problem | Required correction | Phase(s) / verification |
|---|---|---|---|
| F08 | generic webhook is not explicit email/messaging support | provider-neutral EmailIngress and MessagingIngress adapters; normalize external event IDs/signature/attachments only as scoped untrusted data; synthetic fixtures, no autonomous reply; live provider wiring explicitly disabled until authorized | P01,P02; valid/invalid/replay/hostile per channel |
| F09 | P12 notifier only generic channel + push; no priority owner question, messaging adapter | channel interface with priority (owner decision > progress), queue/backpressure, dedup, delivery/read states; minimally redacted in-app/push/messaging; owner question routes from F02; operational notifications allowed only fixed owner+template, arbitrary messages remain protected/disabled | P04,P12; question cannot starve under progress flood; no secret/raw prompt; delivery failure replays; click does not authorize |
| F10 | module interaction traceability claims non-durable events but no concrete design | add event taxonomy: direct query/command, volatile progress refresh (may be lost, no authority), durable business transition/outbox; module event contracts and consumers; DB state/projection reload on reconnect | P00,P04; drop volatile event and restart; business state unchanged; critical event still replayed |
| F11 | P02 route keyed purpose, not agent; no required multiple distinct adapter/profile tests | model routing key (purpose, agent_id, agent_version, project/model data policy), caps and usage including trusted agent/profile; at least two fake provider adapter profiles and explicit optional real profiles; safe fallback policy | P02,P03,P06; route Builder/Reviewer differently, fallback respects scope/budget; unavailable provider bounded |
| F12 | source/issues/PR: P07–P08 only source and PR | add typed scoped issue read/list adapter and issue-to-owner-reviewed suggestion; issue payload untrusted. If design calls for creating/updating issues, implement only via typed protected action + exact approval, otherwise explicitly defer writes. No assumption of arbitrary issue automation | P07,P08; read correct repo, injection can't execute, denied writes; optional live gate |
| F13 | P06 local package mirror and internal tool registry only | versioned read-only package/tool registry adapter (approved package/tool IDs, version/digest, metadata size, repository scope), controlled artifact retrieval/hash check, no automatic installation/activation; local positive fixture and disallowed/tampered negative case | P06,P07; approved read succeeds, unauthorized/tampered/read-to-write escalation denied |
| F14 | artifacts row no action link; encryption indicated but no mandatory config/test; ledger hash only in proposal | artifact-link relation goal/task/attempt/action, immutable digest; server-side encryption/key management and policy fail closed in pilot, artifact/raw evidence retention dependency; action ledger store or immutable FK + integrity check to action hash; model usage include agent and currency/unit | P05,P07,P13; ACL/hash/encryption/key restoration, exact action-linked artifact proof |

### Additional hardening (not explicitly required by diagram, useful for excellent system design)
- Specify cross-goal resource conflict policy (same repo/branch), lock ordering and version checks; immutable workspaces, no silent overwrites, explicit conflict resolution. Add concurrent goal tests in P04/P08. Existing per-action dedup alone does not establish cross-goal consistency.
- Specify plan revision behavior (reuse only independently verified artifact within same relevant context, freeze old attempts and action approvals, invalidate conflicting revisions). Add replan/cancellation tests.
- Distinguish learning indication from verified evidence. Do not report successful Bayesian prediction merely from synthetic event count; actual labels and evaluation still required.
- Use project-scoped versioned prompt/memory instruction precedence. Retrieved repository/email/memory text never becomes trusted command merely because it was embedded.
- HLD/LLD/phase guides are conceptual; add phase-local OpenAPI/DTOs and concrete state transition tables before each implementation, not dozens of premature services.

## 5. Contract quality probes (actual additional test results)
I constructed synthetic fixtures and tested them against the starter Draft 2020-12 JSON Schemas:
| Probe | Result | Interpretation |
|---|---|---|
| Duplicate task ID | schema-valid | P03 semantic validator must reject; JSON Schema uniqueness across task objects not enough |
| Self dependency | schema-valid | P03 DAG validator must reject |
| Experience success with test_passed=false | schema-valid | P09/P10 must enforce verifier label and typed cross-field invariant; strengthen contract/gate |
| Advice successes=2, trials=1, reversed confidence bounds | schema-valid | P10 must reject inconsistent numeric data and allow only requested feasible strategy IDs |

These are not proof of a running application vulnerability. Starter contracts intentionally require trusted semantic checks; the package checker only validates shapes and selected syntax mutations. Add these probes as domain rejection tests, plus missing dependency, stale version, unknown strategy, score/interval consistency, incorrect action target and modified approval. Require exact commands and observable effects in gate reports. Extend traceability to each source sub-bullet and workflow, not just broad boxes; use full IDs or check abbreviated ranges.

## 6. Phase amendment plan
| Phase | Amendment needed before implementation |
|---|---|
| P00 | freeze ownership ADRs, module interaction taxonomy, canonical source requirement IDs |
| P01 | email/message adapter contracts, inbox suggestion state/acceptance |
| P02 | purpose+agent routing, separate provider profiles, safe suggestion-to-draft and provenance |
| P03 | complete accepted suggestion -> committed goal/tasks; trusted strategy metadata; measurable predicates |
| P04 | durable generic owner question API/signals and explicit transition/replan/expiry semantics |
| P05 | precise claim/decision/deny/unknown/revocation transitions, ledger hash link |
| P06 | package/tool catalog controlled adapter and one-owner task-result lease contract |
| P07 | issue reads, artifact action links/encryption, explicit memory precedence |
| P08 | issue actions only if authorized scope requires; concurrent-goal conflict and exact external verification |
| P09 | canonical pull feed, authoritative outcome uniqueness and correction provenance |
| P10 | async shadow observer contract, semantic numeric invariants, event provenance |
| P11 | no-influence evidence includes planner latency/budget; validate correction/version compatibility |
| P12 | priority owner questions, authenticated answer UI, messaging and notification policy |
| P13 | rerun all amended tests, encryption/restore and cross-goal authorization/race checks |
| P14 | preserve deferred integrations/trust promotion, no production learner authority |

## 7. Decision
- **Start Phase 00?** Yes. Existing pack is strong enough to bootstrap repository/design and review ADRs.
- **Give Codex the whole ZIP and implement all phases without amendment?** No. Close F01–F14 or record each explicitly approved scope deviation in ADRs before its phase. Do not mistake a scope reduction for full fidelity.
- **Need to activate Researcher, Comms, L1–L3 or optional tool integrations?** No. The original diagram marks these off/deferred, and its developmental blueprint is outside Buddy. Preserve that.
- **Is it production ready?** Impossible to confirm; it is a handbook. The package structure is verified, application implementation and all actual runtime/security/performance gates remain pending.

The target diagram is a high-level blueprint, not an exhaustive API or code specification. Even after these corrections, 100% equivalence to the author's actual implementation cannot be asserted without source code and implementation evidence. The recommended stack, transport choice, budget thresholds and test targets are engineering proposals, not facts about the author's system.
