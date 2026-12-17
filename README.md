# Buddy + child-ai — phased engineering handbook
Version 2.0 | Audited engineering specification with the P00 local foundation

## P00 local quickstart

Use uv 0.11.3, Docker Engine 28 or later with Docker Compose, and curl. uv selects Python 3.12.13 from `.python-version`. For the quality gates, install Gitleaks 8.30.1 and actionlint 1.7.12 on `PATH`. The [phase ledger](PHASE-LEDGER.md) records owner acceptance.

```sh
make bootstrap
make dev-up
make migrate
curl -fsS http://127.0.0.1:8000/health/live
curl -fsS http://127.0.0.1:8000/health/ready
make check
make dev-down
```

On hosts with the standalone Compose executable, pass `COMPOSE=docker-compose` to Make. Set `BUDDY_API_PORT` to select another loopback port. `dev-up` starts the database, applies Alembic, and waits for the API. `migrate` can be rerun against the same volume. `dev-down` retains the named volume.

Make generates a mode-0600 local credential file under `~/.local/state/buddy-child-ai/p00/local.env`. Override `LOCAL_ENV` with an absolute path outside the checkout. Compose gives the gateway only its PostgreSQL health-check credential. It binds the API on loopback and keeps PostgreSQL on a private network. PostgreSQL integration tests use separate disposable Docker databases and synthetic records.

```sh
go install github.com/zricethezav/gitleaks/v8@v8.30.1
go install github.com/rhysd/actionlint/cmd/actionlint@v1.7.12
make test-gate GATE=P00-T01
make test-phase PHASE=P00
make test-regression THROUGH=P00
```

Put the Go binary directory on `PATH` if needed. The [P00 gate report](evidence/P00-GATE.md) contains exact test commands, manual verification, and rollback instructions. [Developer command reference](docs/operations/P00-Local-Foundation.md).

## Start here
This package translates the supplied Buddy + child-ai target architecture into an incremental build specification. Use it one phase at a time and preserve the evidence for every gate.

1. Read [AGENTS.md](AGENTS.md), [HLD](docs/architecture/01-HLD.md), [LLD](docs/architecture/02-LLD.md) and [repository structure](docs/architecture/03-Repository-Structure.md).
2. Read [trust and threat model](docs/architecture/04-Security-Threat-Model.md), [data and contracts](docs/architecture/05-Data-Contracts.md), [learning design](docs/architecture/06-Learning-Design.md), and [architectural decisions](docs/architecture/07-ADR.md), [traceability](docs/architecture/08-Requirements-Traceability.md), and [algorithm/transaction recipes](docs/architecture/09-Algorithm-and-Transaction-Recipes.md).
3. Copy this package's contents to the planned repository root. Docs and example contracts are implementation inputs; do not treat them as a running backend. Start with a fresh Git repository or inspect existing code before making changes.
4. Read all V2 normative architecture documents (10–14) and the gate catalog in addition to the original HLD/LLD. Do not implement historical V1 audit text as current instructions. Read [Codex playbook](docs/operations/Codex-Playbook.md). Paste the corresponding phase prompt (inside each phase document) into Codex. Point Codex at the repository, not the ZIP.
5. Implement only that phase. Run its checks and ALL previous regression tests. Observe the manual scenarios yourself. Review the diff, security implications, and evidence. Record pass/fail in the gate report and phase ledger; commit and tag only after explicit owner acceptance.
6. Repeat. All integrations begin with deterministic fakes. Never add real secrets to this repository. Never use a production account or repository as a test fixture.

## Implementation sequence (strict dependency chain)
| Phase | Capability delivered | Gate in plain English |
|---|---|---|
| [00](docs/phases/P00-Foundation.md) | Repository, reproducible dev tooling, CI | Clean setup runs lint and smoke tests |
| [01](docs/phases/P01-Access-Inbox.md) | Gateway, owner identity, inbox | External messages cannot create executable work |
| [02](docs/phases/P02-Conversation-Model-Gateway.md) | Conversation, intent, model facade | Structured drafts, bounded costs, no tools |
| [03](docs/phases/P03-Goals-Plans-Registry.md) | Goals/tasks, DAG, registry | Invalid plans rejected before scheduling |
| [04](docs/phases/P04-Durable-Workflow.md) | Temporal supervisor and recovery | Restart after worker kill; no duplicate effect |
| [05](docs/phases/P05-Policy-Executor.md) | Deny-first policy, approvals, executor | Fake writes require exact approval; reconcile unknown |
| [06](docs/phases/P06-Isolated-Agents.md) | Agent runner, Builder, Reviewer, sandbox | Malicious fixture cannot escape or write externally |
| [07](docs/phases/P07-Memory-Artifacts-Read.md) | Scoped context, memory, artifacts, controlled reads | Secrets excluded and scope enforced |
| [08](docs/phases/P08-Protected-Integrations.md) | GitHub protected writes, verification | Live sandbox repository only with owner opt-in |
| [09](docs/phases/P09-Experience-Pipeline.md) | Scrubbing, outbox, ingestion, corrections | Duplicate/crash/replay correctness |
| [10](docs/phases/P10-Statistical-Learner.md) | Advisory learner, snapshots, API | Learns measurable evidence; remains L0 |
| [11](docs/phases/P11-Learner-Evaluation.md) | Evaluation, shadow trust ladder, rollback | No unapproved influence or unvalidated model release |
| [12](docs/phases/P12-Web-Voice-Notifications.md) | Web/mobile interfaces, notifications | Owner can review, approve, cancel and inspect |
| [13](docs/phases/P13-Production-Hardening.md) | Security, load, backup, operational release | Evidence of recoverability and release criteria |
| [14 optional](docs/phases/P14-Research-Extensions.md) | Offline contextual models / research | Research remains isolated and non-authoritative |

## Source diagram
The V1 audit is included as historical input [V1-Architecture-Coverage-Audit.md](reference/V1-Architecture-Coverage-Audit.md); its findings are superseded by [V2 closure matrix](docs/architecture/14-V2-Audit-Closure-and-Requirements.md). Read detailed normative V2 specifications [owner workflow](docs/architecture/10-Owner-Interaction-and-Workflow-State-Machines.md), [authority/data/actions](docs/architecture/11-Authority-Data-and-Action-Contracts.md), [integration/communication](docs/architecture/12-Integration-and-Communication-Contracts.md), [learning pull/provenance](docs/architecture/13-Learner-Pull-Provenance-and-Shadow.md), and [test checkpoint catalog](docs/operations/V2-Test-Checkpoint-Catalog.md). Also read [phase API and contract checklist](docs/operations/V2-Phase-API-and-Contract-Checklist.md), and [V2 quick start/checkpoints](START_HERE_V2.md).

The [supplied architecture image](reference/supplied-architecture.webp) is included for reference.

## Practical milestones
M1 (00–03): plan only. M2 (04–07): local durable agent, no real third-party writes. M3 (08): first narrow external integration. M4 (09–11): experience-driven shadow advice. M5 (12–13): release candidate. P14 is optional; do not block M5 on advanced learning.

## Package map
- **docs/architecture/**: HLD/LLD, repo target tree, boundaries, data ownership, API, learning/evaluation, ADRs, requirements traceability.
- **docs/phases/**: independent detailed instructions, step order, acceptance test IDs, human walkthrough, and copy/paste Codex prompt for each phase.
- **docs/operations/**: test strategy, runbook, deployment/scaling, Codex usage and sources.
- **contracts/**: 27 versioned machine-readable starter schemas and examples, covering ingress, plan, strategy, questions, action, runtime, artifacts, pull feed, advice, model routing and notifications; pin and extend via reviewed contract tests.
- **templates/**: phase evidence, decisions, traceability and progress.
- **scripts/check_package.py**: checks handbook structure, bidirectional source/phase/gate manifest, schema examples, invalid mutations and reference semantic fixtures; it does not execute the future application.

## Decisions made for you (review in Phase 00)
Python/FastAPI + PostgreSQL + Temporal; modular monolith for core; separately isolated worker, executor, sandbox and learner processes; React/TypeScript + Expo; Redis and object storage introduced only when needed. Use one logical supervisor, not one machine; one policy authority, not one privileged model. Initial deployment is single-owner, local-first. No live deployment, repository changes, or production claims have been made by this handbook.

Original diagram specifies L0 shadow, L1–L3 deferred. We preserve that. P14 suggests research, not enabling limitless autonomy or production self-modification.

See [sources and assumptions](docs/operations/References.md).
