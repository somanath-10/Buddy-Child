# Start here — audited V2 engineering package
This is the **design and phased implementation specification** following the V1 audit. The [README](README.md) contains the P00 foundation quickstart. Use the [phase ledger](PHASE-LEDGER.md) for acceptance status and the V1 audit in reference/ for historical traceability.

## Required reading order
1. README.md and AGENTS.md.
2. HLD (01), LLD (02), repository structure (03), threat model (04), data/API (05), learning/evaluation (06), ADRs (07), traceability overview (08), algorithm recipes (09).
3. V2 normative workflows (10), authority/action/storage (11), integrations/module communication (12), pull ingestion/provenance/L0 (13), audit closure and source subrequirement matrix (14).
4. docs/operations/V2-Phase-API-and-Contract-Checklist.md; V2-Test-Checkpoint-Catalog.md (fixture setup, 12 full scenarios, individual gate commands), Test-Strategy, Codex-Playbook, Runbook, Scaling-Deployment.
5. contracts/ and traceability/ (machine-readable schema examples and requirement/gate manifests); validation report. Do not implement every service at P00.

## Suggested checkpoints
| Milestone | Phases | Owner should personally demonstrate |
|---|---|---|
| M1 — Foundation + intent/plan | 00–03 | clean reproducible setup, fake incoming channels, accept suggestion only creates draft, explicit goal commit and valid DAG/strategy pin |
| M2 — Durable agent + authorization | 04–07 | kill worker, answer question while down, resume, exact fake approval and no duplicate effect, isolated agent and controlled reads, encrypted linked artifact |
| M3 — First integration | 08 | fake branch/PR exact approvals, issue read/suggestion, concurrent conflict and uncertain-effect recovery; live disposable smoke optional |
| M4 — Advisory learning | 09–11 | learner stops while Buddy works, pull/ACK/replay/correction, trustworthy outcome, statistical score changes and async L0 no influence |
| M5 — Owner-facing release | 12–13 | voice read-back, separate answers/approvals, queue priority, audit/recovery and measured load/backup |
| Optional research | 14 | isolated offline experiment only, no active trust promotion or disabled agents enabled |

## First Codex prompt
```text
Act as a principal software engineer and system architect. Read AGENTS.md,
README.md, START_HERE_V2.md, all 14 architecture documents, the V2 API/contract
checklist, checkpoint catalog and Codex playbook. Read P00-Foundation.md.
Inspect repository and dependencies before changes. Review ADR A01–A23,
one-owner writer matrix, communication taxonomy and phase gate setup.
Implement only P00, with actual pinned tooling/migrations/test runner.
Run P00-T01–P00-T09 and provide per-gate evidence with exact commands and
observed effect counts. Never mark tests that did not run PASS. Record
open issues, rollback, diff and evidence/P00-GATE.md. Stop until I accept.
```

For the next phase paste that phase's own prompt, include previous accepted report and actual repository changes. Implement source, unit and integration tests in the same phase. Do not use stale V1 instructions. At every gate inspect state and effect counts; only owner signs phase ledger and optionally commits/tags. P00 must install gate runner and map all IDs from traceability/gates.json. The docs-only package validator can be run immediately, but application tests await implementation.

## What stays deferred
Researcher/Comms disabled, optional standard-protocol tool integrations deferred, L1–L3 owner-controlled future review, developmental blueprint research outside Buddy, no automatic issue mutation/merge/deploy/arbitrary messaging or dynamic tool install. Live providers selected/configured only by owner, fake tests and scoped smoke required before any live activation.

## V2 counts
40 source boxes, 121 granular source requirements, 14 audit fixes with explicit gate evidence, 159 planned gates (152 mandatory core, 1 optional live smoke, 6 optional research). Source diagram is high-level; equivalence to author's unseen code cannot be claimed. Exact package validation and counts in VALIDATION_REPORT.md.
