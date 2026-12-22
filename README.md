# Buddy

**AI agents should ask before they act.** This repository has two things built on that idea:

| | What it is | Status |
|---|---|---|
| **[Buddy Guard](guard/README.md)** | Shows you each action an AI app wants to take with its MCP tools, and runs it only if you say yes. One file, no packages, no account | Ready to use, version 0.1 |
| **Buddy + child-ai** | A full assistant platform: goals, durable workflows, approvals, isolated agents and a learner that only advises | Development fixture. Not for production |

## Use Buddy Guard now

You need Python 3.9 or later. Try the harmless demo, then protect your own AI apps:

```sh
curl -fsSLO https://raw.githubusercontent.com/somanath-10/Buddy-Child/main/guard/buddy_guard.py
python3 buddy_guard.py demo
python3 buddy_guard.py setup
```

`setup` finds Claude Desktop, Claude Code, Cursor, Windsurf and VS Code, shows what it will
change, and asks first. `undo` reverses it. Read
[what it does not protect](guard/README.md#what-it-does-not-do) before relying on it.

Everything below is about the larger platform.

# Buddy + child-ai

Buddy turns a scoped owner request into a draft, an explicitly committed goal, and a
tracked workflow. Questions and protected action approvals are separate decisions.
child-ai learns from scrubbed, verified outcomes and reports advice in L0 shadow mode;
it cannot plan, approve, or execute Buddy's work.

**Release status:** P00–P12 have local fixture evidence. P13 is blocked by container
security findings; P14 has not started. There is no production release, live integration,
or higher-trust learner activation. See the [phase ledger](PHASE-LEDGER.md) and
[production-hardening evidence](evidence/Buddy-Production-Hardening-GATE.md).

## Start here

| I want to… | Open |
|---|---|
| Try Signal Desk in a browser | [Run Buddy + child-ai locally and sign in](docs/operations/P12-Local-Signal-Desk.md) |
| Try owner workflows or mobile | [Web and Android walkthrough](docs/operations/P12-Local-Signal-Desk.md) · [Daily owner routines](docs/operations/Buddy-Production-Readiness.md#what-to-use-buddy-for-first) |
| Edit or verify code | [Developer setup and project map](START_HERE_V2.md) · [Repository rules](AGENTS.md) |
| See what is verified vs simulated | [Feature coverage](docs/operations/Buddy-Feature-Coverage.md) · [Phase ledger](PHASE-LEDGER.md) · [Local validation](evidence/Buddy-Local-Validation.md) · [Repository cleanup](evidence/Buddy-Repository-Cleanup.md) |
| Prepare a release candidate | [Prepare, scan, and run the full local release gate](docs/operations/P13-Local-Release.md) · [Pilot and recovery checklist](docs/operations/Buddy-Production-Readiness.md) |
| Investigate or recover a fixture | [Incident runbook](docs/operations/Runbook.md) · [Fleet Signal](docs/operations/P13-Fleet-Signal.md) · [Model capacity recovery](docs/operations/P13-Model-Capacity-Recovery.md) |

## P00 local quickstart

Use uv 0.11.3, Docker Engine 28 or later with Docker Compose, and curl.
uv selects the Python version from [.python-version](.python-version). Use an isolated
local engine for tests. These commands exercise the backend health routes only:

```sh
make bootstrap
make dev-up
curl -fsS http://127.0.0.1:8000/health/live
curl -fsS http://127.0.0.1:8000/health/ready
make dev-down
```

`dev-up` applies migrations and waits for readiness. `dev-down` keeps the local database
volume. The generated local credential file defaults to
`~/.local/state/buddy-child-ai/p00/local.env`; override `LOCAL_ENV` with an absolute path
outside the checkout. Use an unused loopback port via `BUDDY_API_PORT` if needed. With
standalone Compose, pass `COMPOSE=docker-compose` to Make. See the
[foundation command reference](docs/operations/P00-Local-Foundation.md).

For checks without starting the stack use `make lint typecheck check-package`.
A focused phase run is `make test-phase PHASE=P00`; use `make check THROUGH=P00` for
the equivalent foundation regression plus preflight. Bare `make` / `make check`
default through P13 and require the release fixtures; neither replaces
the exact-image release workflow. The [test strategy](docs/operations/Test-Strategy.md)
explains which checks need which services.

## Check the web and mobile clients

Use Node.js **22.18 or later** for both clients, including the mobile Node tests.
CI pins Node.js 22.24.0 and installs each client's checked-in npm lock. Keep lifecycle
scripts enabled for the mobile package so its pinned Metro compatibility patch is applied.

```sh
(cd apps/web-console && npm ci --no-audit --no-fund && npm test && npm run build)
(cd apps/mobile-app && npm ci --no-audit --no-fund && npm test && npm run typecheck && npm run build:android)
```

These commands typecheck and exercise client code, build the web console, and bundle the
Android JavaScript offline after installation. They do not start Buddy, exercise the
native app on an emulator, or replace the P12/P13 end-to-end and release checks.

## Implementation sequence (strict dependency chain)

Phases are the specification; operations guides explain the implemented local fixtures.
Actual test and approval status lives in the [phase ledger](PHASE-LEDGER.md).

| Phase | Specification | Local guide |
|---|---|---|
| P00 | [Foundation](docs/phases/P00-Foundation.md) | [Setup and health](docs/operations/P00-Local-Foundation.md) |
| P01 | [Access and inbox](docs/phases/P01-Access-Inbox.md) | [Owner scope and fixture ingress](docs/operations/P01-Local-Access-and-Inbox.md) |
| P02 | [Conversations and model gateway](docs/phases/P02-Conversation-Model-Gateway.md) | [Conversation and intent drafts](docs/operations/P02-Local-Conversation.md) |
| P03 | [Goals, plans and registry](docs/phases/P03-Goals-Plans-Registry.md) | [Explicit commit and plan validation](docs/operations/P03-Local-Goals.md) |
| P04 | [Durable workflow](docs/phases/P04-Durable-Workflow.md) | [Local Temporal and worker](docs/operations/P04-Local-Workflow.md) |
| P05 | [Policy and executor](docs/phases/P05-Policy-Executor.md) | [Exact approvals and fake executor](docs/operations/P05-Local-Executor.md) |
| P06 | [Isolated agents](docs/phases/P06-Isolated-Agents.md) | [Sealed synthetic sandbox](docs/operations/P06-Local-Sandbox.md) |
| P07 | [Memory, artifacts and reads](docs/phases/P07-Memory-Artifacts-Read.md) | [Scoped reads and encrypted artifacts](docs/operations/P07-Local-Memory-Artifacts.md) |
| P08 | [Protected integrations](docs/phases/P08-Protected-Integrations.md) | [Separate fake branch and PR approvals](docs/operations/P08-Local-Fake-Git.md) |
| P09 | [Experience pipeline](docs/phases/P09-Experience-Pipeline.md) | [Isolated learner and replay](docs/operations/P09-Local-Verified-Experience.md) |
| P10 | [Statistical learner](docs/phases/P10-Statistical-Learner.md) | [L0 shadow advice](docs/operations/P10-Local-Shadow-Advice.md) |
| P11 | [Learner evaluation](docs/phases/P11-Learner-Evaluation.md) | [Frozen synthetic holdout](docs/operations/P11-Local-Evaluation.md) |
| P12 | [Web, voice and notifications](docs/phases/P12-Web-Voice-Notifications.md) | [Signal Desk and simulated voice](docs/operations/P12-Local-Signal-Desk.md) |
| P13 | [Production hardening](docs/phases/P13-Production-Hardening.md) | [Release gate](docs/operations/P13-Local-Release.md) |
| P14 optional | [Research extensions](docs/phases/P14-Research-Extensions.md) | Not started; separate owner approval required |

## Source diagram and records

The [source diagram](reference/supplied-architecture.webp), [V1 audit](reference/V1-Architecture-Coverage-Audit.md)
and [original documentation package validation](VALIDATION_REPORT.md) are historical
inputs, not current runtime instructions or application test results. For current
behavior and acceptance criteria, use the [developer guide](START_HERE_V2.md),
[architecture gap closure](docs/architecture/14-V2-Audit-Closure-and-Requirements.md),
[checkpoint catalog](docs/operations/V2-Test-Checkpoint-Catalog.md), and the
[phase ledger](PHASE-LEDGER.md).

## Licence

[MIT](LICENSE). Third-party packages keep their own licences.
