# V2 — Original architecture coverage and audit closure
All 40 top-level boxes mapped; 38 planned operational boxes specified; optional standard-protocol integrations and developmental research intentionally deferred. Source diagram is high-level; this is a complete planned specification of its visible requirements, not proof of runtime equivalence or implementation. Every ID below has expected evidence and phase owner. Gate status remains NOT RUN until Codex implements and executes.

## Audit remediation F01–F14
| Audit finding | V2 correction | Normative file | Gate IDs |
|---|---|---|---|
| F01 | Inbox accept -> authenticated editable draft -> explicit commit; source lineage | `10-Owner-Interaction-and-Workflow-State-Machines.md` | P01-T11, P02-T10, P03-T07, P12-T08 |
| F02 | Durable owner questions separate from approvals | `10-Owner-Interaction-and-Workflow-State-Machines.md` | P04-T07, P04-T08, P04-T12, P05-T12, P12-T09 |
| F03 | Canonical learner-initiated pull feed and narrow ACK | `13-Learner-Pull-Provenance-and-Shadow.md` | P09-T08, P09-T09, P09-T12, P13-T10 |
| F04 | One owner per record / narrow ports / immutable outcome | `11-Authority-Data-and-Action-Contracts.md` | P00-T07, P06-T09, P07-T08, P08-T09, P09-T07, P13-T08 |
| F05 | Trusted strategy selection & authoritative outcome lineage | `13-Learner-Pull-Provenance-and-Shadow.md` | P03-T08, P06-T09, P08-T09, P09-T10, P10-T11 |
| F06 | Mandatory nonblocking L0 observer; predecision watermark | `13-Learner-Pull-Provenance-and-Shadow.md` | P10-T06, P10-T09, P10-T10, P11-T07, P11-T08 |
| F07 | Explicit action/goal state machine, deny/expiry/unknown/cancel | `11-Authority-Data-and-Action-Contracts.md` | P04-T12, P05-T08, P05-T09, P05-T10, P08-T11 |
| F08 | Distinct webhook/email/messaging ingress ports data-only | `12-Integration-and-Communication-Contracts.md` | P01-T03, P01-T08, P01-T09, P01-T10, P02-T11 |
| F09 | Priority fixed-owner notifier, messaging and question UI | `12-Integration-and-Communication-Contracts.md` | P04-T07, P12-T09, P12-T10, P12-T11, P12-T12 |
| F10 | Direct + volatile + durable module classes | `12-Integration-and-Communication-Contracts.md` | P00-T08, P04-T10, P12-T12 |
| F11 | Purpose+agent/version/data policy routing and two fake profiles | `12-Integration-and-Communication-Contracts.md` | P02-T04, P02-T08, P02-T09, P06-T10 |
| F12 | Code hosting issue read/list and untrusted suggestion; issue writes explicitly off | `12-Integration-and-Communication-Contracts.md` | P07-T07, P08-T10 |
| F13 | Read-only package/tool catalog, pinned digest/positive and denial tests | `12-Integration-and-Communication-Contracts.md` | P06-T07, P06-T08, P07-T11 |
| F14 | Encrypted action-linked artifacts, ledger hash and cost currency | `11-Authority-Data-and-Action-Contracts.md` | P02-T08, P05-T09, P07-T08, P07-T09, P07-T11, P13-T09 |

## Detailed source subrequirements (canonical IDs)
Each component ID matches the V1 audit box ID; each requirement ID maps specific visible sub-bullets. Deferred source features are explicitly tested disabled in P00/P13 and optional P14; do not treat their missing implementation as omission.

### 1.1 — Phone App (specified)
Normative design: `docs/architecture/10-Owner-Interaction-and-Workflow-State-Machines.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R1_1.01 | Voice input, transcript, read-back and confirmation | P12-T03 |
| R1_1.02 | Commands and scoped goal tracking | P12-T01, P12-T03, P12-T07 |
| R1_1.03 | Exact authenticated approvals distinct from voice/questions | P12-T04, P12-T09 |

### 1.2 — Web Console (specified)
Normative design: `docs/architecture/10-Owner-Interaction-and-Workflow-State-Machines.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R1_2.01 | View goal/task/inbox/artifacts/learning status | P12-T01, P12-T02 |
| R1_2.02 | Control commit, approve, decline, cancel and reconnect with truthful state | P12-T04, P12-T05, P12-T08, P12-T09, P12-T12 |

### 1.3 — Edge Proxy (specified)
Normative design: `docs/architecture/04-Security-Threat-Model.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R1_3.01 | Secure gateway, TLS/routing/private backend | P01-T04, P13-T01 |
| R1_3.02 | Rate limits and trust forwarded headers only | P01-T04, P13-T08 |

### 1.4 — Gateway (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R1_4.01 | Verify caller identity, verified provider signatures | P01-T01, P01-T03, P01-T08, P01-T09 |
| R1_4.02 | Validate requests and resolve project ownership | P01-T02, P01-T10 |
| R1_4.03 | Apply rate/body size limits and fail closed | P01-T04, P13-T01 |

### 1.5 — Untrusted Senders (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R1_5.01 | Email source envelope and dedup, sender data not authority | P01-T08, P01-T10 |
| R1_5.02 | Messaging source envelope and configured channel scope | P01-T09 |
| R1_5.03 | Webhook signature/replay | P01-T03 |
| R1_5.04 | Data-only summary; never tools or actions | P01-T05, P02-T03, P02-T11 |

### 2.1 — Conversation & Voice (specified)
Normative design: `docs/architecture/10-Owner-Interaction-and-Workflow-State-Machines.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_1.01 | Voice and dialogue | P02-T01, P12-T03 |
| R2_1.02 | Routing and read-back | P02-T08, P12-T03 |
| R2_1.03 | Confidence and context, clarification for ambiguity | P02-T02, P02-T07, P04-T07 |

### 2.2 — Goals & Tasks (specified)
Normative design: `docs/architecture/10-Owner-Interaction-and-Workflow-State-Machines.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_2.01 | Decide and explicitly commit once | P03-T03, P03-T07 |
| R2_2.02 | Classify intent into typed draft/goal | P02-T01, P02-T02, P03-T01 |
| R2_2.03 | Keep original owner words, source provenance and version | P02-T10, P02-T11, P03-T07 |
| R2_2.04 | Task status owner, transitions, verification | P03-T04, P04-T05, P08-T09 |

### 2.3 — Context & Memory (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_3.01 | Instructions by scope and explicit precedence, conflicts clarify | P07-T01, P07-T02, P07-T10 |
| R2_3.02 | Project facts, provenance, freshness | P07-T01, P07-T02, P07-T06 |
| R2_3.03 | Conversation context and authorization before retrieval | P02-T07, P07-T01 |
| R2_3.04 | No secrets in memory, model data or logs | P07-T03, P13-T02 |

### 2.4 — Inbox (Untrusted Data) (specified)
Normative design: `docs/architecture/10-Owner-Interaction-and-Workflow-State-Machines.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_4.01 | Summaries and suggested tasks, data-only | P01-T05, P02-T03, P02-T11 |
| R2_4.02 | Owner review, accept -> draft -> explicit commit -> task | P01-T06, P01-T11, P02-T10, P03-T07, P12-T08 |
| R2_4.03 | Never call tools/actions from ingress | P01-T05, P01-T08, P01-T09, P07-T07 |

### 2.5 — Notifier (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_5.01 | Owner questions/approval priority, durable separate answer | P04-T07, P12-T09, P12-T10 |
| R2_5.02 | Phone push and messaging fixed owner channels | P12-T06, P12-T11 |
| R2_5.03 | Task and goal updates, delivery/read/retry and reconnect | P12-T06, P12-T12, P13-T11 |

### 2.6 — GoalWorkflow (Supervisor) (specified)
Normative design: `docs/architecture/10-Owner-Interaction-and-Workflow-State-Machines.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_6.01 | 1 Plan goals with committed constraints | P03-T01, P04-T01 |
| R2_6.02 | 2 Decompose into typed tasks and strategy proposals | P03-T01, P03-T08 |
| R2_6.03 | 3 Validate plan scope, criteria, DAG, budgets, versions | P03-T02, P03-T06, P03-T08 |
| R2_6.04 | 4 Select capability and agent with pinned registry | P03-T05, P06-T10 |
| R2_6.05 | 5 Arrange dependencies with verified ready-set | P03-T01, P03-T09, P04-T01 |
| R2_6.06 | 6 Coordinate execution, concurrent slots and replan | P04-T09, P04-T11, P06-T01, P08-T02 |
| R2_6.07 | 7 Retry bounded same logical action, classify unknown | P04-T03, P05-T05, P05-T06, P05-T11 |
| R2_6.08 | 8 Human decision when needed, separate question vs approval | P04-T04, P04-T07, P04-T08, P05-T02, P05-T12 |
| R2_6.09 | 9 Verify completion using actual evidence, partial/unknown explicit | P04-T05, P04-T12, P08-T05, P08-T09, P08-T11 |

### 2.7 — Capability Registry (specified)
Normative design: `docs/architecture/02-LLD.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_7.01 | Agent profiles/versions pinned | P03-T05, P03-T08 |
| R2_7.02 | Capabilities and approved tools | P03-T06, P06-T02, P06-T10 |
| R2_7.03 | Input/output contracts | P03-T02, P06-T09 |
| R2_7.04 | Risk class and resource limits | P03-T06, P06-T05 |
| R2_7.05 | Feature flags/status, Builder active, Reviewer read-only | P03-T05, P06-T01, P06-T02 |
| R2_7.06 | Researcher and Comms off (explicit source restriction) | P00-T03, P03-T05, P13-T12 |

### 2.8 — Durable Workflow (specified)
Normative design: `docs/architecture/02-LLD.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_8.01 | Workflow run and step records, one scheduling history | P04-T01, P04-T06 |
| R2_8.02 | Task leases/reference and heartbeats, stale fence | P04-T02, P04-T05, P06-T05, P06-T09 |
| R2_8.03 | Timers and signals, early/duplicate/replay | P04-T04, P04-T07, P04-T08 |
| R2_8.04 | Retry and expiry handling | P04-T03, P04-T08, P05-T08 |
| R2_8.05 | Restart/recovery | P04-T02, P04-T06, P13-T03 |
| R2_8.06 | Single source of workflow state, domain read projection | P00-T07, P04-T10, P04-T11 |

### 2.9 — Module Interaction (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_9.01 | Direct synchronous typed calls, ownership | P00-T07, P00-T08 |
| R2_9.02 | Async nondurable module events, safe drop/reorder | P00-T08, P04-T10, P12-T12 |
| R2_9.03 | Persistent data via DB, critical commands survive result/retry/restart | P04-T06, P04-T10, P09-T01 |

### 2.10 — Model Gateway (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_10.01 | Route by purpose AND agent/version/data policy | P02-T08, P02-T09, P06-T10 |
| R2_10.02 | Limits and budgets atomic | P02-T04, P02-T08 |
| R2_10.03 | Fallbacks and timeouts bounded and scoped | P02-T05, P02-T09 |
| R2_10.04 | Record usage/cost profile and currency | P02-T06, P02-T08 |

### 2.11 — Policy (specified)
Normative design: `docs/architecture/11-Authority-Data-and-Action-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_11.01 | Normalize/hash exact typed action | P05-T02, P05-T09 |
| R2_11.02 | Evaluate allow/deny/needs approval | P05-T01, P05-T08 |
| R2_11.03 | Bind/revalidate approval to exact immutable action | P05-T02, P05-T03, P05-T12 |

### 2.12 — Executor (specified)
Normative design: `docs/architecture/11-Authority-Data-and-Action-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_12.01 | Revalidate decision/current approval and kill switch | P05-T02, P05-T03, P05-T08 |
| R2_12.02 | Action ledger ID/hash/status/receipt | P05-T04, P05-T09 |
| R2_12.03 | Reconcile unknown outcome before any retry | P05-T05, P05-T06, P05-T10, P08-T03, P08-T11 |
| R2_12.04 | Only protected external writes through Executor | P05-T07, P05-T12, P08-T01, P13-T08 |

### 2.13 — Learning Boundary (specified)
Normative design: `docs/architecture/13-Learner-Pull-Provenance-and-Shadow.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R2_13.01 | Scrub/filter authoritative outcomes, no raw data/secrets | P09-T04, P09-T10, P09-T13 |
| R2_13.02 | Durable outbox and corrections | P09-T01, P09-T05, P09-T11 |
| R2_13.03 | Asynchronous delivery by learner pull, independent availability | P09-T06, P09-T08, P09-T09 |

### 3.1 — Agent Runner (specified)
Normative design: `docs/architecture/02-LLD.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R3_1.01 | Lease and heartbeat via owner port/fence | P04-T05, P06-T05, P06-T09 |
| R3_1.02 | Cancellation/limits | P06-T05 |
| R3_1.03 | Sandbox lifecycle/reaper | P06-T01, P06-T03, P06-T05 |

### 3.2 — Execution Sandbox (specified)
Normative design: `docs/architecture/02-LLD.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R3_2.01 | Per-task isolated restricted workspace | P06-T01, P06-T02, P06-T03 |
| R3_2.02 | Allowlisted controlled network, default deny | P06-T04 |
| R3_2.03 | Resource limits | P06-T05 |
| R3_2.04 | Timeout/cleanup and stale result rejection | P06-T05, P06-T09 |

### 3.3 — Egress Proxy (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R3_3.01 | Controlled outbound access through typed broker | P06-T04, P06-T07, P07-T04 |
| R3_3.02 | Allowlist destination and operation, no uploads/registry activation | P06-T08, P07-T04, P08-T01 |

### 4.1 — Model Providers (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R4_1.01 | Multiple profiles for different purposes; two distinct fake adapters, optional real opt-in | P02-T05, P02-T08, P02-T09 |

### 4.2 — Speech & Push Services (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R4_2.01 | Voice transcription and consent/read-back | P12-T03 |
| R4_2.02 | Fixed owner push and notifications | P12-T06, P12-T11 |

### 4.3 — Code Hosting (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R4_3.01 | Scoped immutable source read | P07-T04 |
| R4_3.02 | Scoped issue reads, issue-to-inbox and no unapproved mutation | P07-T07, P08-T10 |
| R4_3.03 | Separate protected branch and PR creation, exact verify/read | P08-T02, P08-T03, P08-T04, P08-T08 |

### 4.4 — Package & Tool Registries (specified)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R4_4.01 | Approved metadata/version/digest read-only contract; positive artifact fixture | P06-T07, P07-T11 |
| R4_4.02 | Controlled read broker rejects unknown/tampered/write/install/activation | P06-T04, P06-T08 |

### 4.5 — Optional Tool Integrations (deferred)
Normative design: `docs/architecture/12-Integration-and-Communication-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R4_5.01 | Standard protocol adapters explicitly deferred, no automatic discovery/tool authority | P00-T03, P13-T12, P14-T05, P14-T06 |

### 5.1 — Data Ownership & Operational Truth (specified)
Normative design: `docs/architecture/11-Authority-Data-and-Action-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R5_1.01 | One authoritative owner per record and least privilege | P00-T07, P06-T09, P09-T07, P13-T08 |
| R5_1.02 | Goals own goal status and meaning | P03-T03, P03-T04 |
| R5_1.03 | Tasks own identity/status/attempts | P03-T04, P04-T05, P06-T09 |
| R5_1.04 | Workflow owns steps/leases/history (refs not raw content) | P04-T02, P04-T06, P07-T03 |
| R5_1.05 | Policy owns proposals/decisions/approvals | P05-T01, P05-T02, P05-T12 |
| R5_1.06 | Executor owns ledger and receipts | P05-T04, P05-T09, P08-T03 |
| R5_1.07 | Learning Boundary owns outbox/delivery offsets; learner owns cursor | P09-T01, P09-T08, P09-T09 |
| R5_1.08 | Model Gateway owns requests/usage/cost records | P02-T04, P02-T06, P02-T08 |
| R5_1.09 | Verification owns immutable outcomes/provenance | P08-T09, P09-T10 |

### 5.2 — Secrets (specified)
Normative design: `docs/architecture/11-Authority-Data-and-Action-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R5_2.01 | Secure credential store, narrow identities and no model/runtime access | P05-T07, P07-T03, P13-T01 |

### 5.3 — Artifact Storage (specified)
Normative design: `docs/architecture/11-Authority-Data-and-Action-Contracts.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R5_3.01 | Encrypted and scoped storage with integrity/actual key attestation | P07-T05, P07-T09, P13-T09 |
| R5_3.02 | Generated bundles and artifacts linked to tasks and actions | P06-T01, P07-T08, P08-T09 |
| R5_3.03 | Cleanup and retention, protect evidence/hold | P07-T06, P07-T11 |

### 6.1 — Ingestion (specified)
Normative design: `docs/architecture/13-Learner-Pull-Provenance-and-Shadow.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R6_1.01 | Pull events at least once by durable cursor (no push) | P09-T06, P09-T08 |
| R6_1.02 | Unique event ID and offset; narrow ACK | P09-T02, P09-T03, P09-T09 |
| R6_1.03 | Deduplicate and safe replay/checkpoint | P09-T05, P09-T06, P09-T11, P09-T12 |

### 6.2 — Learning Engine (specified)
Normative design: `docs/architecture/13-Learner-Pull-Provenance-and-Shadow.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R6_2.01 | Learn from scrubbed verified experiences, no fabricated labels | P09-T10, P10-T01, P10-T02 |
| R6_2.02 | Predictions and scores with uncertainty/abstain | P10-T01, P10-T04, P10-T08 |
| R6_2.03 | Replay and snapshot/recovery | P10-T03, P10-T11, P11-T04 |

### 6.3 — Learner Store (specified)
Normative design: `docs/architecture/13-Learner-Pull-Provenance-and-Shadow.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R6_3.01 | Transactional state and cursor | P09-T02, P09-T03 |
| R6_3.02 | Safe replay/repeats and consistent corrections | P09-T05, P09-T11, P09-T12, P10-T02, P10-T03 |

### 6.4 — Read-only Advice API (specified)
Normative design: `docs/architecture/13-Learner-Pull-Provenance-and-Shadow.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R6_4.01 | Ranked suggestions by allowed IDs or abstain | P10-T04, P10-T07, P10-T08 |
| R6_4.02 | Fast timeout/circuit breaker; separate async observer | P10-T05, P10-T09, P11-T08 |

### 6.5 — Trust Ladder (Advisory) (specified)
Normative design: `docs/architecture/06-Learning-Design.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R6_5.01 | L0 shadow log only, never changes plan or budget | P10-T06, P10-T09, P10-T10, P11-T01, P11-T08 |
| R6_5.02 | L1–L3 owner-controlled deferred; promotion denied in V2 | P11-T05, P13-T12, P14-T05, P14-T06 |
| R6_5.03 | Never grants execution authority | P09-T07, P10-T07, P11-T05, P13-T08 |

### 6.6 — Developmental Blueprint (deferred)
Normative design: `docs/architecture/06-Learning-Design.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R6_6.01 | Long-term grounding, memory/structure mapping research outside Buddy; offline optional only | P00-T03, P13-T12, P14-T01, P14-T02, P14-T03, P14-T04, P14-T06 |

### 7.1 — Observability (specified)
Normative design: `docs/operations/Runbook.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R7_1.01 | Traces/metrics/logs/alerts including feed lag and UNKNOWN | P13-T02, P13-T04, P13-T11 |

### 7.2 — Audit & Safety (specified)
Normative design: `docs/architecture/04-Security-Threat-Model.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R7_2.01 | Audit log, redaction and integrity | P01-T07, P02-T06, P13-T01, P13-T02 |
| R7_2.02 | Feature flags/kill switch, no new dispatch while uncertain | P03-T05, P05-T01, P05-T10, P13-T03 |

### 7.3 — Delivery Pipeline (specified)
Normative design: `docs/operations/Test-Strategy.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R7_3.01 | Tests, scenarios, all prior regressions and release gates | P00-T02, P00-T09, P13-T06, P13-T07, P13-T12 |

### 7.4 — Deployment (specified)
Normative design: `docs/operations/Scaling-Deployment.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R7_4.01 | Single server as needed, reproducible lock/images, bounded measured scaling | P00-T01, P13-T04, P13-T06, P13-T11 |

### 7.5 — Backup & Recovery (specified)
Normative design: `docs/operations/Runbook.md`.
| ID | Source requirement / V2 behavior | Gates |
|---|---|---|
| R7_5.01 | Database, Temporal, learner, artifacts, keys and restore | P13-T05, P13-T09, P13-T10 |
| R7_5.02 | Defined measured RPO/RTO before enabling writes | P13-T05, P13-T10 |

## Source design principles and additional engineering requirements
| ID | Requirement | Gates |
|---|---|---|
| K01 | Single entry point (one front door) | P01-T01, P01-T04, P13-T08 |
| K02 | Single orchestration flow (GoalWorkflow) | P04-T01, P04-T06, P04-T11 |
| K03 | Clear authority boundary (policy + executor) | P05-T07, P05-T08, P05-T12 |
| K04 | Isolated learning, advisory only | P09-T07, P10-T09, P11-T08 |
| K05 | Durable and recoverable, idempotent/reconciled | P04-T02, P05-T05, P09-T02, P13-T10 |
| K06 | Modular and incremental, extend instead of replace | P00-T03, P00-T09, P13-T12 |
| X01 | Concurrent goals same target claim/fence/reconcile | P04-T11, P05-T11, P08-T07, P08-T08, P13-T11 |
| X02 | Immutable bounded replanning/compatible artifact reuse | P03-T09, P04-T09, P08-T09 |
| X03 | Memory precedence and trusted instructions | P07-T10, P02-T11 |
| X04 | Calibration/baseline/held-out learning evidence and candidate rollback | P11-T01, P11-T02, P11-T03, P11-T04, P11-T06, P11-T07, P11-T09 |
| X05 | Schema/semantic mutation reference fixtures and gate reporting | P00-T09, P03-T08, P09-T10, P10-T08, P13-T12 |
| ENG-P00-T04 | Supplementary engineering checkpoint: DB stopped | P00-T04 |
| ENG-P00-T05 | Supplementary engineering checkpoint: Migration from empty DB and rerun | P00-T05 |
| ENG-P00-T06 | Supplementary engineering checkpoint: Scan repo, logs and CI config | P00-T06 |
| ENG-P06-T06 | Supplementary engineering checkpoint: invalid test result/test failure and malicious repo text | P06-T06 |
| ENG-P08-T06 | Supplementary engineering checkpoint: optional permitted live disposable repo smoke | P08-T06 |

## Machine-readable evidence indexes
See `traceability/requirements.json` and `traceability/gates.json`; both cross-reference full test IDs, no abbreviated ranges. The checker verifies exact box list, audit ID set, all references, phase gate IDs and reverse mappings. Runtime pass status requires owner-reviewed evidence.
