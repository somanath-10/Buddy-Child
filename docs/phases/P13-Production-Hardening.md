# P13 — Production hardening, scalability, security and recovery
**Depends on:** P12. **Goal:** measured local/pilot release candidate; no automatic deployment. **Study:** SLOs, OpenTelemetry, capacity planning, chaos, backup/PITR, safe rollout.
## Implementation sequence
1. Inventory threat model and permissions; verify each negative security test S01–S23. Run static/dependency/secret/container scans; review vulnerability severity and exceptions. Verify TLS/proxy/CORS/CSRF/session expiry, secret manager roles/rotation, DB grants, network ACL, sandbox restrictions and trusted images. Use isolated staging with synthetic data. Severe findings block release.
2. Instrument structured logs, metrics and traces via OpenTelemetry: goal queue depth/age, duration/state, Activity attempts/heartbeats, sandbox utilization/timeouts, model token/cost reservations, policy decision counts, approval wait, action UNKNOWN age, outbox lag/gaps, ingest failures, advice coverage/latency. Correlation IDs, redaction/sampling, bounded cardinality; no secrets/prompt. Create Grafana dashboard and actionable alerts.
3. Chaos matrix: kill API, worker, runner, Executor just before/after fake provider effect, PostgreSQL transient downtime, Temporal restart, object storage unavailable, child-ai outage, relay ACK loss. Expected statuses and recovery; no duplicate protected effect, no invalid success. Test kill switch and owner cancellation; record in-flight effects and manual reconciliation. Run replay old workflow histories during upgrade.
4. Load tests on reproducible hardware, fixture provider only: test API concurrency 1/10/20/50, active workflows 1/5/20/50, sandbox cap 4 initially. Measure p50/p95/p99, throughput, error %, queue time, DB connections, resource consumption, backlog and cost; saturation/backpressure at caps, no unbounded wait. Separate external latency and human waiting. Report bottleneck, changes and before/after. Do not claim 10k concurrent until tested. Autoscale by queue depth/age only after measured behavior; cap provider budget.
5. Backups: a supported PostgreSQL consistent backup + WAL/PITR, Temporal persistence backup per supported strategy, learner state/checkpoints/event feed, object artifacts and encryption keys separately protected. Define coordinated restore/checkpoint strategy; record action ledger and external refs for reconciliation before enabling writes. Restore into clean isolated environment, verify hashes, DB relationships, workflow recovery, outbox cursor and scoped secrets; measure RPO/RTO. Unknown effects reconciled manually/fake. Backup credentials least privilege.
6. CI/CD: full regression, architecture/schema compatibility, migration upgrade/rollback plan, workflow history replay, build reproducible images with digest/SBOM, scans, staging smoke, manual promotion. Expand-contract DB migrations; worker version compatibility; canary/read-only/flags disabled first. Document rollback not destructive DB downgrade, preserve ledger/advice separation. No deployment or remote config update without owner approval.
7. Release review: gate report with objective results vs HLD targets, deviations, unresolved risks, signed owner decision; live integrations and higher trust disabled unless explicitly accepted. Run incident and restore drills from operations/runbook. Document pilot topology and cost estimates based on measurements, not guesses.
## V2 implementation requirements (mandatory)
- Re-run all original and V2 gate IDs, direct writer/DB grants and authority tests, every ingress channel, suggestion->goal, question->resume, provider profiles, catalog/issues, target races, unknown cancel, artifact encryption/actual key restore, pull feed/ACK/replay, L0 isolation and priority messaging. Trace canonical source sub-requirements and F01–F14 closure; skipped mandatory check blocks release, optional live flags stay off.
- Validate pilot artifact encryption attestation and restored key version/digest with actual supported object store, no plaintext fallback, scope and retention/hold preserved. Restore Buddy DB + Temporal + artifacts + learner checkpoint/archived feed, handle learner restored behind ACK floor, reconcile unknown effects and disabled writes; measure RPO/RTO. Test pull backlog capacity and observer outage separately from goal workflow; no learned authority.
- Run concurrent-goal load on same and independent target keys, priority notification flood, capped provider/budgets and queue. Security S01–S16 plus V2 threat additions S17–S23; no real third-party effects without explicit opt-in. Release checklist owner acceptance, feature flags, pilot conditions.
## Expected files
infrastructure/{observability,backup,compose}/, .github/workflows/, tests/{load,chaos,security}/, docs/operations deployment/runbook changes, evidence/P13-GATE.md, release checklist.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P13-T01 | full S01–S23/security audit + scans | no unresolved critical/high issues without reviewed blocker resolution |
| P13-T02 | metrics/traces/alerts and redaction | correlated trace, bounded cardinality, actionable alarms, no secrets |
| P13-T03 | chaos/kill-switch matrix and workflow replay | recovery, bounded failures, no duplicate external effect |
| P13-T04 | measured load/saturation/concurrency test | p95/throughput/error/queue/CPU/DB graphs; backpressure, targets vs actual |
| P13-T05 | restore to clean environment | measured RPO/RTO, data hashes/state/cursors, reconciliation before writes |
| P13-T06 | reproducible fresh setup, CI release and rollback drill | pinned image/version, migration and rollback evidence, owner signoff |
| P13-T07 | full E2E smoke across all accepted phases | complete synthetic workflow plus learner L0, status/audit/evidence |
| P13-T08 | all V2 authority and integration boundary gates incl DB grants and notification exception | scope/owner permissions, known channel/provider/catalog only, no hidden protected write |
| P13-T09 | encrypted artifact store + key rotation/restore and action link integrity | actual attestations/hashes/links, fail closed when key missing; backups recover |
| P13-T10 | restore learner behind ACK/retention floor and unknown action ledger | archive/checkpoint replay, exact cursor, no blind dispatch; measured RPO/RTO |
| P13-T11 | concurrent target claims, question priority under load, observer outage | no duplicate writes, bounded queue and measured P0 SLA; core no learner dependency |
| P13-T12 | traceability manifest and all mandatory prior tests collected/executed | source sub-bullets, all F01–F14 gates mapped; blocked/unrun not passed, live disabled |
## Owner walkthrough
Review dashboard while load test runs. Stop workers and learner, exercise kill switch. Restore backup into isolated stack; manually check goal/task/action receipts and learner counts. Run full fresh setup and smoke. Review open findings; accept only within measured pilot conditions.
## Stop gate
No claims of production readiness without actual tests; if RPO/RTO or security gates fail, mark blocked and remedy, keep external writes disabled. User must separately authorize deployment.
## Codex prompt
Implement P13 only. Run full security, chaos, load and restore gates with safe synthetic fixtures; instrument observability, CI and rollback runbooks. Report measured targets versus actual including hardware and untested conditions, P13-T01–T12 and entire regression. Do not deploy or use production data. evidence/P13-GATE.md; stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P13-T12; preserve prior gate IDs. Report per-requirement evidence and stop.
