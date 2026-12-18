# P02 conversation and model gateway gate report

**17 December 2026 | Local gate: PASS | Progression: owner-approved on passing required checks.**
P01 was accepted. No commit, push, hosted CI, live model provider, or deployment was used.
Tested local snapshot: base `96ffe1cb69fda3e232d653981457ed8830aad614`; source/test/contract SHA-256 `319862ac8b19c4fac394f7e637c09c5ca954c738864905126a49c554f295ca0b`.

## Scope and files

- `src/buddy/conversation/`: scoped owner messages, editable versioned DRAFT or CLARIFY records, trusted fixture scope mapping, no authority from model output.
- `src/buddy/model_gateway/` and `src/integrations/model_providers/`: purpose/caller/policy-gated deterministic profiles, bounded attempts/fallback, typed output and an atomic SQL budget with integer usage.
- `src/buddy/inbox/suggestions.py`: independent untrusted summary, bound source and expiry, versioned owner decisions and same-transaction idempotent draft creation.
- Gateway/auth wiring, additive migration `0003_conversation_model`, ownership notes, API snapshot and 29 paired JSON contracts, P02 tests, and P00/P01 compatibility regressions.

No goal, task, workflow, tool, or live provider is enabled. P02 retains typed OpenAPI errors and keeps P01 historical route assertions pinned while testing current Compose ingress separately.

## Executed commands

macOS arm64, Python 3.12.13, Docker 29.5.2 via Colima, disposable PostgreSQL and fixture adapters.

| Command | Exit | Observed |
|---|---:|---|
| Ruff check and format over source, migrations, tests and check runners | 0 | Lint clean, 62 files formatted |
| `.venv/bin/python -m mypy --cache-dir <temp>` | 0 | 55 source files clean |
| `.venv/bin/python scripts/check_package.py` | 0 | 29/29 schema example pairs; all fixture checks passed |
| `.venv/bin/python scripts/run_gates.py regression P02 --output-dir <temp>` | 0 | 47 tests passed in 41.01 seconds; 31 mandatory checkpoints passed |

| Gate | Requirement IDs | Passed / collected | Result |
|---|---|---:|---|
| [P00-T01](P02/P00-T01.json) | R7_4.01 | 1/1 | PASS |
| [P00-T02](P02/P00-T02.json) | R7_3.01 | 1/1 | PASS |
| [P00-T03](P02/P00-T03.json) | R2_7.06, R4_5.01, R6_6.01, K06 | 10/10 | PASS |
| [P00-T04](P02/P00-T04.json) | ENG-P00-T04 | 1/1 | PASS |
| [P00-T05](P02/P00-T05.json) | ENG-P00-T05 | 1/1 | PASS |
| [P00-T06](P02/P00-T06.json) | ENG-P00-T06 | 1/1 | PASS |
| [P00-T07](P02/P00-T07.json) | R2_8.06, R2_9.01, R5_1.01, F04 | 2/2 | PASS |
| [P00-T08](P02/P00-T08.json) | R2_9.01, R2_9.02, F10 | 2/2 | PASS |
| [P00-T09](P02/P00-T09.json) | R7_3.01, K06, X05 | 1/1 | PASS |
| [P01-T01](P02/P01-T01.json) | R1_4.01, K01 | 1/1 | PASS |
| [P01-T02](P02/P01-T02.json) | R1_4.02 | 2/2 | PASS |
| [P01-T03](P02/P01-T03.json) | R1_4.01, R1_5.03, F08 | 1/1 | PASS |
| [P01-T04](P02/P01-T04.json) | R1_3.01, R1_3.02, R1_4.03, K01 | 3/3 | PASS |
| [P01-T05](P02/P01-T05.json) | R1_5.04, R2_4.01, R2_4.03 | 2/2 | PASS |
| [P01-T06](P02/P01-T06.json) | R2_4.02 | 1/1 | PASS |
| [P01-T07](P02/P01-T07.json) | R7_2.01 | 1/1 | PASS |
| [P01-T08](P02/P01-T08.json) | R1_4.01, R1_5.01, R2_4.03, F08 | 1/1 | PASS |
| [P01-T09](P02/P01-T09.json) | R1_4.01, R1_5.02, R2_4.03, F08 | 1/1 | PASS |
| [P01-T10](P02/P01-T10.json) | R1_4.02, R1_5.01, F08 | 1/1 | PASS |
| [P01-T11](P02/P01-T11.json) | R2_4.02, F01 | 2/2 | PASS |
| [P02-T01](P02/P02-T01.json) | R2_1.01, R2_2.02 | 1/1 | PASS |
| [P02-T02](P02/P02-T02.json) | R2_1.03, R2_2.02 | 2/2 | PASS |
| [P02-T03](P02/P02-T03.json) | R1_5.04, R2_4.01 | 2/2 | PASS |
| [P02-T04](P02/P02-T04.json) | R2_10.02, R5_1.08, F11 | 1/1 | PASS |
| [P02-T05](P02/P02-T05.json) | R2_10.03, R4_1.01 | 1/1 | PASS |
| [P02-T06](P02/P02-T06.json) | R2_10.04, R5_1.08, R7_2.01 | 1/1 | PASS |
| [P02-T07](P02/P02-T07.json) | R2_1.03, R2_3.03 | 1/1 | PASS |
| [P02-T08](P02/P02-T08.json) | R2_1.02, R2_10.01, R2_10.02, R2_10.04, R4_1.01, R5_1.08, F11, F14 | 1/1 | PASS |
| [P02-T09](P02/P02-T09.json) | R2_10.01, R2_10.03, R4_1.01, F11 | 1/1 | PASS |
| [P02-T10](P02/P02-T10.json) | R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P02-T11](P02/P02-T11.json) | R1_5.04, R2_2.03, R2_4.01, F08, X03 | 1/1 | PASS |

## Local smoke and walkthrough

Rebuilt the loopback demo against P02. Liveness and readiness returned 200. The scoped
owner request produced DRAFT and deploy=false; the ambiguous request produced CLARIFY.
A second fixture owner was denied access (404). Read-only SQL verified Alembic
`0003_conversation_model` and zero workflow commands. The duplicate suggestion
acceptance, grant denial, malformed output, timeout/fallback and concurrent budget
checks are in the gate JSONs above. See the [local owner walkthrough](../docs/operations/P02-Local-Conversation.md).

## Limits and rollback

No throughput claim. Model profiles are fixtures and are never backed by a real provider
during P02. Unknown spend remains conservatively reserved; a process interruption can
require operator review of a pending slot. Physical data purge and production deployment
are later work. Stop a loopback stack with Compose down without volumes. A destructive
downgrade is deliberately refused; back up non-disposable data and validate rollback
against a separate restored database rather than deleting conversation or audit history.
No application rollback was exercised in this phase.
