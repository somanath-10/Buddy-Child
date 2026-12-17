# Recommended target repository structure
This is the END-STATE source tree, not scaffold files already implemented. Create modules only in their phase. Use a Python monorepo with separately installable deployables or a single workspace packaging configuration. Enforce import rules (architecture tests); shared contracts cannot import arbitrary domain modules. All apps depend on contracts and narrow ports; no shared database write repository.
```text
buddy-child-ai/
├── README.md                     # this handbook entry
├── AGENTS.md                     # mandatory Codex guardrails
├── pyproject.toml                # pinned Python, workspace/test/lint/type settings
├── uv.lock                       # reproducible lock
├── Makefile                      # standard local commands
├── .env.example                  # non-secret placeholders only
├── .gitignore
├── .github/workflows/
│   ├── ci.yml                    # changed code, full regression, contracts
│   └── security.yml              # secret/dependency/image scanning
├── apps/
│   ├── web-console/              # React + TypeScript + Vite
│   │   ├── src/{api,auth,features,components,routes}/
│   │   ├── tests/
│   │   └── package.json
│   └── mobile-app/               # Expo/React Native; P12
│       ├── src/{api,auth,voice,approvals,notifications}/
│       └── tests/
├── src/
│   ├── buddy/
│   │   ├── gateway/              # HTTP composition root, auth middleware
│   │   ├── identity/             # session/actor/project authorization
│   │   ├── conversation/         # dialogue -> intent draft
│   │   ├── goals/                # goal aggregate, commit, verification criteria
│   │   ├── tasks/                # task domain and transitions
│   │   ├── plans/                # DAG validator and pure scheduler
│   │   ├── context/              # context assembly
│   │   ├── memory/               # fact/retrieval/access/retention
│   │   ├── inbox/                # untrusted ingress data only
│   │   ├── notifier/             # priority owner notification outbox/delivery
│   │   ├── owner_decisions/      # typed question/answer, not action approval
│   │   ├── module_events/        # direct ports, volatile hints, durable command bridge
│   │   ├── artifact_service/     # sole artifact metadata/link owner
│   │   ├── shadow_observer/      # separate async L0 process, no planner inputs
│   │   ├── workflows/            # one GoalWorkflow, signals, activities
│   │   ├── capability_registry/  # typed versions/tool IDs and flags
│   │   ├── model_gateway/        # adapters, routing, budget/usage
│   │   ├── policy/               # canonicalization, rules, approvals
│   │   ├── verification/         # evidence and completion predicates
│   │   └── learning_boundary/    # scrubber, pull feed/ACK, corrections
│   ├── executor/                 # separate trusted deployable
│   │   ├── service.py            # action ID only
│   │   ├── ledger.py             # ledger state/atomic claims
│   │   ├── reconcile.py          # provider effect checks
│   │   └── ports.py
│   ├── agent_runtime/            # separate runner, no protected credentials
│   │   ├── runner/
│   │   ├── sandbox/
│   │   ├── egress_proxy/
│   │   ├── tools/
│   │   └── agents/{builder,reviewer}/
│   ├── child_ai/                 # independent service and DB
│   │   ├── ingestion/            # learner-initiated cursor pull; no push endpoint
│   │   ├── engine/
│   │   ├── store/
│   │   ├── advice_api/
│   │   ├── trust_ladder/
│   │   └── evaluation/
│   ├── integrations/
│   │   ├── model_providers/
│   │   ├── github/               # source/issues/PR read and separate protected writes
│   │   ├── ingress/{email,messaging,webhook}/
│   │   ├── catalogs/{package,tool}/
│   │   ├── messaging/            # fixed-owner notification adapter
│   │   ├── speech/
│   │   ├── push/
│   │   └── fake_provider/
│   └── common/                   # DTOs, errors, tracing, settings only
├── contracts/                    # versioned JSON Schemas + examples
├── configs/                      # capability, risk and model policy; reviewed
├── migrations/
│   ├── buddy/                    # domain schema ownership
│   ├── executor/                 # ledger
│   └── child_ai/                 # separate DB
├── infrastructure/
│   ├── compose/
│   ├── proxy/
│   ├── sandbox-images/
│   ├── observability/
│   └── backup/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── contract/
│   ├── e2e/
│   ├── security/
│   ├── chaos/
│   ├── load/
│   └── fixtures/                 # synthetic data only
├── evaluations/{datasets,baselines,reports}/
├── docs/{architecture,phases,operations}/
├── scripts/
├── templates/
└── evidence/                     # sanitized gate reports; ignore raw logs
```
## Inside a domain module
`domain.py` pure entities/invariants; `schemas.py` transport DTO; `service.py` use case + transactions; `ports.py` Protocols; `repository.py` implements owned persistence; `routes.py` thin HTTP if exposed; adapters composed in app entrypoint. Small modules may use fewer files. Do not force duplicated boilerplate.
## Dependency rules
- API calls domain services, never raw DB tables of another owner.
- Workflow Activities call domain services/adapters; Workflow definition imports no I/O clients.
- Runner exposes task result; cannot import executor credentials/adapters or policy grant methods.
- Executor alone imports protected write adapter and obtains scoped credentials via secret manager; app launches separate identity.
- child_ai imports contracts only, has its own DB connection and no Buddy write endpoint/client.
- Shared schemas versioned; no circular imports; tests fail on forbidden dependencies.
## Git strategy
main = accepted phase only. Branch feature/phase-XX-short-name; small reviewable commits; phase-XX-passed tag only after owner accepts. Maintain gate evidence and phase ledger, pin versions in lockfiles, review migrations and ADRs. No force push. No real credentials, private repository blobs, production logs or customer data in evidence.
