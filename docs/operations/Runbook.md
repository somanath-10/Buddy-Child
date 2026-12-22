# Operational runbook and incident drills
| Symptom | Inspect | Safe action | Verify |
|---|---|---|---|
| Goal stuck committed | start command `last_error` and workflow id | restart relay; an `EXHAUSTED` command retries itself every five minutes, or use `--redrive-exhausted`; review `CONFLICT` and `REJECTED` by hand | one workflow, no duplicate |
| Worker crash | Temporal history/Activity attempts, runner lease | restart compatible worker; reap stale sandbox | resumed tasks, no duplicate effect |
| Approval expired/revoked | exact action/hash/policy version | stop pending action; request new decision only if still in scope | deny until current approval |
| Executor unknown result | ledger attempt, provider actual state | disable affected action type, reconcile exact target; manual review if ambiguous | recorded evidence, never blind retry |
| Suspected prompt injection | scope, attempted operations, audit | deny/disable affected capabilities, isolate workspace, review data | no unauthorized action; preserve evidence |
| Credential leak | affected identities and secret manager audit | revoke/rotate scoped creds, disable external writes, investigate exposure | old token invalid, no secret in data/logs |
| Quarantined target after a goal ended | ledger state and provider receipt | leave the Executor running; `executor.worker --recheck <action-uuid>` rereads once. Never delete the claim. After an hour the owner can release the target | settled only by exact proof, no second send |
| Expired text cleanup failing | `retention` logs and `--check` | restore the database role or connection; stop the service to pause erasure | counts only in logs, `more_due` false |
| Sandbox not cleaned | trusted task labels, lease/fence | terminate stale workload via manager, check quotas | no stale result or orphan |
| Learner down/backlog | feed lag, pull/ACK errors, learner cursor and delivery offsets | disable advice, restore learner from approved checkpoint/tail, pull by durable cursor and ACK idempotently | Buddy goals unaffected, cursor converges |
| Poisoned label or dataset | source ID/schema/snapshot | emit authorized correction or tombstone, rebuild, reject candidate | corrected counts, no operational change |
| Version mismatch | workflow replay and schema contract CI | route to compatible worker/restore compatible app; no destructive rollback | previous started runs continue |
| DB/Temporal outage | readiness, backups and data integrity | pause new goal/action writes, restore supported service | cross-store reconciliation before enable |
## V2 targeted incidents
| Symptom | Inspect | Safe action | Verify |
|---|---|---|---|
| Owner question stuck or expired | question version/digest, deadline, answer/signal outbox | replay accepted signal or expire with CAS; never invent decision | same workflow resumes once or terminal failure/partial |
| Suggestion accepted twice | source suggestion ID/acceptance key/draft | return existing draft; reject conflict; no auto-commit | one draft, zero goal until explicit commit |
| Same target blocked | resource claim, fence, exact provider state | reconcile existing action; quarantine unknown, no force push | one exact effect; second goal conflict/new reviewed target |
| Learner behind ACK retention floor | actual durable cursor, feed offset, archive/checkpoint manifest | restore compatible checkpoint/tail using approved replay, never skip seq or forge ACK | exact stats/digest, no core work blocked |
| Learner reports `LINEAGE_MISMATCH` | whether Buddy's database was restored to an earlier point | keep the stream stopped; replay an approved archive into a fresh learner store | matching digest at the same watermark |
| Invalid event/correction | stream seq, canonical digest, prior outcome/revision | quarantine affected stream, validated archive replay or reviewed compatibility fix | no cursor beyond gap; other streams safe |
| Shadow observer backlog | queue/drop metric, model watermark | disable diagnostic observer only; never block planner | same plan, action hashes and budget |
| Owner notification starvation | P0 queue and reserved slots, P2 flood | coalesce progress, retry fixed owner delivery, in-app fallback | P0 visible and bounded; no unauthorized sends |
| Artifact key unavailable or hash mismatch | key ref/config/links and backup | deny read/publish, restore approved key or blob; reapprove if artifact changed | encrypted exact digest and scope verified |

## Kill switch sequence
1. Authorized owner/operator disables new protected writes (authoritative config), suspend starts/deferred capabilities if needed.
2. Executor verifies current flag immediately before dispatch. Cancel running sandboxes and track outcomes. In-flight external call may finish; reconcile all ledger UNKNOWN/EXECUTING.
3. Disable shadow observer/learner pull if suspect; preserve outbox for replay.
4. Preserve sanitized evidence; rotate any exposed credentials; review affected scopes and receipts. Notify owner.
5. Fix and run regressions, check external state and action receipts, re-enable only by explicit owner signoff.
## Restore checklist
Restore isolated DB, Temporal, object blobs, learner checkpoint/event feed, keys and config version from compatible point; validate migration versions, relationship integrity, artifact hashes, goal history, pending approvals expiry/revocation, ledger and provider receipts, outbox/cursor consistency and service permissions. Keep writes disabled; reconcile uncertain effects against actual provider when authorized. Measure recovery time and data loss. Run synthetic e2e. Document manual owner approval before switching traffic.
