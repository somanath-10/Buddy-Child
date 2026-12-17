# Trust boundaries and threat model
## Trust classification
Trusted: verified identity and scope, deterministic policy code/config, protected executor process, validated database transitions, artifact integrity verifier, authorized owner approval. Untrusted: models, agent text/code, browser input, audio, inbound messages, repository files, retrieved memory, dependency packages, learner advice, external response bodies. Trust transport authentication is not content authorization.
## Permission matrix
| Principal | Commit goal | Update own record | Execute local sandbox | Protected external write | Read secrets | Publish advice |
|---|---|---|---|---|---|---|
| Scoped owner | yes | via APIs | request only | approve only | no raw service secrets | no |
| Gateway | validate | inbox/identity via ports | no | no | identity only | no |
| Workflow worker | orchestrate committed goal | task/domain via ports | request runtime | request executor by ID | no write credential | no |
| Policy | no | decisions/approvals | no | no | signing/verification only | no |
| Executor | no | ledger | no | yes, action-scoped and fresh approval | narrowly scoped | no |
| Runner / Builder | no | result only | scoped | no | no | no |
| Reviewer | no | evidence only | read-only task | no | no | no |
| Learner | no | learner DB only | no | no | no Buddy secrets | structured advisory only |
| External sender | no | inbox ingestion through validated route | no | no | no | no |
## Threat register and tests
| ID | Threat | Mitigation + observable proof |
|---|---|---|
| S01 | Direct/indirect prompt injection in source, inbox, output, advice | model outputs proposals; policy denies unauthorized operations; hostile fixtures never trigger write |
| S02 | IDOR/cross-project leaks | verify resource scope at every access; actor from token; two-scope test across records/artifacts |
| S03 | Approval substitution/replay | canonical exact payload/hash + expiry + actor + policy version; concurrent claims; mutation tests |
| S04 | TOCTOU/revocation | execution-time policy check and fence; disable kill switch denies future dispatch; document already in-flight effect limits |
| S05 | Duplicate action / lost response | stable ID, ledger, provider reconciliation; inject success-then-timeout; no second write |
| S06 | Sandbox escape / privilege escalation | nonroot, read-only host separation, no engine socket, no privileged containers, stronger isolation for hostile code; no claim of perfect isolation |
| S07 | SSRF / network bypass | default deny direct DNS/network, scoped read broker, no forwarding arbitrary URLs; restrict redirects/private ranges and validate resolved target; network tests |
| S08 | Credential exfiltration | scoped short-lived credentials in trusted adapters; secret scan fixtures, logs, artifact outputs, event schemas and traces |
| S09 | Resource exhaustion / cost runaway | deadline, process/CPU/memory/disk quotas, tool/turn budgets, global concurrency, request sizes and rate limits |
| S10 | Poisoned memory / experience | provenance, data allowlists, validation with correction events; quarantine invalid/conflicting events; evaluate held-out slices |
| S11 | Supply chain | lockfile, hash/pin sandbox images, scan dependencies and images, review install hooks and registry policy |
| S12 | Audit tampering | append-only semantics, restricted DB permissions, off-host export/retention; detect deletion and validate recovery |
| S13 | Untrusted rendered content | escaped text/diffs, sanitize rich content, no arbitrary HTML/link execution, CSP, CSRF checks for cookie sessions |
| S14 | Service impersonation / event replay | separate service identities/network ACLs, signed or mutually authenticated calls, timestamp/replay window, durable event IDs |
| S15 | Learning boundary bypass | learner independent DB user/network, no route/credential to operational write functions, tests with compromised learner simulation |
| S16 | Wrong external target | resolve repo installation and exact immutable commit/hash; approved scope checked before write; sandbox repo fixture |
## V2 additional threat and failure cases
| ID | Threat | Required prevention and gate |
|---|---|---|
| S17 | Inbox acceptance or question reply used as permission | separate owner-reviewed draft commit, questions vs approval records, deny protected effect; P02-T10 P04-T08 P05-T12 |
| S18 | Wrong logical owner or fabricated verified outcome/strategy | one writer/DB grants, verification and selection lineage, event idempotency; P00-T07 P06-T09 P08-T09 P09-T10 |
| S19 | Learner feed abuse or cursor/ACK corruption | authenticated scoped pull, exact monotonic narrow ACK only, archive and gap quarantine; P09-T08 P09-T09 P09-T11 P09-T12 |
| S20 | Shadow observer delays or influences planner | separate async queue/budget, predecision snapshot, no planner read; P10-T09 P10-T10 P11-T08 |
| S21 | Concurrent goals race same external target | exact resource claim, fence, immutable approved base/commit, conflict/reconcile; P05-T11 P08-T07 P08-T08 |
| S22 | Notifier used to send arbitrary messages or flood questions | verified owner recipient/template, priority reserved capacity, no reply approval; P12-T10 P12-T11 P12-T12 |
| S23 | Missing encryption/altered action-linked artifact or key loss | actual encrypted store/fail closed, metadata link/hash and key-restore attestation; P07-T08 P07-T09 P13-T09 |

## Operational controls
Deny by default, kill switch stored in authoritative trusted config/DB with versioned audit, checked by gateway/workflow and Executor. Owner can stop new work; running sandbox cancellation and pending action reconciliation separately tracked. Do not treat an HTTP timeout as evidence that remote write was cancelled. Escalate unknown to manual review. No automated policy/config changes by model/learner. Use HTTPS, secure session cookies/CSRF or appropriate bearer token, OIDC in pilot; dev-only seeded auth explicitly environment-gated, never default in shared environment.
## Sandbox release gate
Local restricted container is development tooling, not proof against arbitrary hostile executable escape. Until stronger isolation/profile and adversarial tests pass, run only owned synthetic fixtures on a disposable host, no host credentials, no production repositories, no unsafe tool execution. Egress goes through operation-scoped broker, not a generic CONNECT proxy. Only allow necessary dependency reads using disposable controlled mirrors and pin hashes. Do not let sandbox access internal metadata endpoints, policy, DB or executor.
## Learning safety
Persist sanitized enum/numeric fields only; reject extra keys, raw strings except fixed IDs/controlled enums. IDs pseudonymized or random scoped opaque IDs; minimize linkage; check uniqueness and version. Secret-detection heuristics are supplemental, not primary controls. Correct/remove underlying experiences; rebuild from corrected data; neural training cannot promise exact forgetting without evidence. Advice contains IDs of allowed strategies, scores and abstain; no instructions, commands, credentials, action grants, policy modifications or goal creation.
