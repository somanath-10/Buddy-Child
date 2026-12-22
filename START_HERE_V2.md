# Start here — Buddy developer guide

Use the [README](README.md) to run the local fixture and the [phase ledger](PHASE-LEDGER.md)
to pick the next authorized work. This repository contains runnable fixture code, plus
specifications and historical inputs. Do not restart P00 or replace this checkout with
the original ZIP. P13 is blocked and P14 remains out of scope until separately approved.

## Required reading order

1. [Repository rules](AGENTS.md), [README](README.md), and [phase ledger](PHASE-LEDGER.md).
   Inspect the working tree, active phase, and latest relevant gate report before changing code.
2. Architecture 01–09: [HLD](docs/architecture/01-HLD.md), [LLD](docs/architecture/02-LLD.md),
   [target tree](docs/architecture/03-Repository-Structure.md), [threat model](docs/architecture/04-Security-Threat-Model.md),
   [data/API](docs/architecture/05-Data-Contracts.md), [learning](docs/architecture/06-Learning-Design.md),
   [ADRs](docs/architecture/07-ADR.md), [traceability](docs/architecture/08-Requirements-Traceability.md),
   and [transaction recipes](docs/architecture/09-Algorithm-and-Transaction-Recipes.md).
3. Normative architecture 10–14: [owner workflow](docs/architecture/10-Owner-Interaction-and-Workflow-State-Machines.md),
   [authority and storage](docs/architecture/11-Authority-Data-and-Action-Contracts.md),
   [integrations and communication](docs/architecture/12-Integration-and-Communication-Contracts.md),
   [learner pull and L0](docs/architecture/13-Learner-Pull-Provenance-and-Shadow.md),
   and [audit closure](docs/architecture/14-V2-Audit-Closure-and-Requirements.md).
4. [API and contract checklist](docs/operations/V2-Phase-API-and-Contract-Checklist.md),
   [test checkpoint catalog](docs/operations/V2-Test-Checkpoint-Catalog.md), and
   [test strategy](docs/operations/Test-Strategy.md).
5. Use the [development playbook](docs/operations/Codex-Playbook.md) for changes and the
   [release runbook](docs/operations/P13-Local-Release.md) for release qualification.

## Project map

| Path | Purpose |
|---|---|
| `guard/` | Buddy Guard: standalone approval gate for other AI apps. Shares no code, data or credentials with Buddy |
| `apps/web-console/`, `apps/mobile-app/` | Signal Desk in React/Vite and Expo/React Native, each with its own npm lock |
| `src/buddy/`, `src/child_ai/` | Trusted Buddy domains and separately isolated learner |
| `src/agent_runtime/`, `src/executor/`, `src/integrations/`, `src/common/` | Sealed fixture runner, protected-effect executor, integration ports/adapters, and shared contracts |
| `migrations/buddy/`, `migrations/child_ai/` | Separate schemas, roles and migration history |
| `infrastructure/`, `configs/` | Local Compose and test infrastructure, observability, backup fixture, and reviewed configuration |
| `contracts/`, `traceability/` | Versioned schemas with examples and machine-readable requirement/gate mapping |
| `tests/`, `evaluations/`, `scripts/` | Gate-mapped checks, frozen synthetic evaluation, and entry points |
| `docs/architecture/`, `docs/phases/`, `docs/operations/` | Design and authority rules, implementation checkpoints, and runnable walkthroughs |
| `evidence/`, `templates/` | Recorded results and reusable evidence templates; ignored `evidence/.run/` is private run output |
| `reference/`, [VALIDATION_REPORT.md](VALIDATION_REPORT.md) | Original source diagram, historical V1 audit, and original design-package validation |

## Change and verify

- Work on the current authorized phase. Review the scope, then keep changes and tests
  together. Run targeted checks and the relevant prior regression; record the exact
  command, result, environment, missing checks, and rollback. Local PASS is not owner
  acceptance. Never advance through a failed, blocked or unrun mandatory gate.
- `make lint typecheck check-package` runs static and package checks, not application
  acceptance. `make test-gate GATE=P00-T01`, `make test-phase PHASE=P00`, and
  `make test-regression THROUGH=P00` show the supported scoped commands. Choose the
  appropriate phase and supply its isolated fixtures. The [checkpoint catalog](docs/operations/V2-Test-Checkpoint-Catalog.md)
  specifies all 152 mandatory P00–P13 IDs and seven optional IDs, not a test result.
- Hosted CI runs the portable P00–P11 subset. The complete P13 gate additionally needs
  a disposable Android fixture and an independent security scan that matches the exact
  prepared images. Follow the [release instructions](docs/operations/P13-Local-Release.md).
  A passing test never authorizes deployment or live provider access.

## What stays deferred

P14 research, L1–L3 influence, arbitrary shell or tool installation, live integrations,
external writes and deployment are not implied by this checkout. Test on synthetic
fixtures. Preserve existing phase evidence, contracts, migrations and source references
when cleaning the working tree.
