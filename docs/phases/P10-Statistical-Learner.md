# P10 — child-ai statistical learning engine, snapshots and read-only advice
**Depends on:** P09. **Goal:** demonstrate actual experience-driven probabilistic learning without modifying LLM weights or operational behavior. **Study:** Bayesian estimates, sample size, uncertainty, state replay, abstention.
## Implementation sequence
1. Define stable context features and accepted strategies from architecture/06-Learning-Design.md. Task, exact strategy version, selector and verification rule version, agent major version matter; merge contexts only via explicit reviewed normalization. Include executed strategy ID and known selector version (not hypothetical suggestion). Use verified success/failure labels, track excluded outcomes separately.
2. Implement contribution table keyed by event_id. In one learner transaction update S,N and state cursor, excluding unknown/denied/cancelled. Correction reverses previous contribution and applies new one; reject impossible counts; preserve provenance. If new context/strategy unknown, quarantine or abstain. No data from user messages/live repo.
3. Beta posterior estimate: alpha=1+S, beta=1+N-S, mean=alpha/(alpha+beta), credible interval via validated numerical implementation. For synthetic strategy A successes18/20 -> mean 19/22; B 11/20 -> 12/22. Verify numeric accuracy and interval bounds. Use sufficient evidence and abstention criteria configurable by reviewed policy; no causal claim.
4. Store learner versions/checkpoints: algorithm/config/schema hash, data watermark + state checksum, timestamp, metrics. Snapshot consistency under ingestion lock or repeatable-read snapshot; rebuild from corrected history/checkpoint and tail. Atomic version publication, previous version retained, corruption test. Handle event deletions by rebuilding affected state.
5. Internal read-only API rank(context): validate allowed strategy IDs, candidate scores/count/confidence intervals/model_version; no generated commands or grants. Abstain on unknown, sparse, stale, incompatible or overlapping uncertainty per configurable thresholds. Strict schema/timeouts/size; no arbitrary query of raw events. Use private service auth.
6. Integrate separate L0 observer: capture sanitized predecision context; observer computes asynchronously (late results diagnostic only), Buddy shadow observer owns observation with predecision as_of context, model version/data watermark and trusted snapshot availability time, late flag and actual executed strategy later; do not pass advice into planner LLM or registry selection. Feature flag for shadow logging only. Timeout (suggest 300ms), circuit breaker, safe abstain; mandatory independent asynchronous observer; no planner wait, no shared operational budget or queue. Record observation data without private task text.
7. Provide isolated learner summary route via Buddy, test read-only boundaries and compare decisions with observer disabled/enabled. Record toy synthetic experience dataset and interpret results.
## V2 implementation requirements (mandatory)
- Apply doc 13 canonical stats/strategy/label invariants; contribution keyed original event (stream/outcome) and correction revision; no resurrection after tombstone. Versioned snapshot with exact cursor watermark and canonical checksum, replay equivalence; validate event provenance. Grade math with deterministic known counts (18/20, 11/20), intervals and abstention; validate success<=trials, low<=mean<=high and expected mean, finite, unique/requested strategy IDs, schema and contextual compatibility.
- Mandatory separate async Buddy shadow observer worker/queue/service account. Snapshot sanitized context before final strategy choice with as_of, allowed IDs and trusted correlation. No advice in planner prompt, registry policy or workflow state, no synchronous waiting or operational budget usage; bounded diagnostic queue may drop with metric. Observer calls read-only advice with timeout/breaker, records model version/watermark, late data leakage flag; UI only after execution. Link actual chosen strategy/outcome later using trusted opaque correlation. Late or post-decision trained advice excluded from prospective evaluation.
- Compare deterministic same goal with learner fast/slow/off/hostile/malformed: identical plan/actions, planner inputs, tool routing and budget; noncritical observation latency independent. Reject invalid numeric/strategy/authority fields; no real model training required. Fail clear rather than abort core.
## Expected files
src/child_ai/{engine,store,advice_api,trust_ladder}/, src/buddy/shadow_observer/{service,store,worker}.py, tests/fixtures/experiences.jsonl, tests/unit/test_beta_ranker.py, tests/integration/test_learner.py, API docs.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P10-T01 | 18/20 and 11/20 synthetic labelled trials | expected posterior means, interval/confidence correct |
| P10-T02 | duplicate/correction/tombstone/unknown label | counts correct; no negative trials or false success |
| P10-T03 | checkpoint and replay/corruption | equal checksum/statistics; invalid checkpoint rejected, rollback possible |
| P10-T04 | insufficient/unknown/stale context and invalid strategy IDs | abstain or reject, never arbitrary action |
| P10-T05 | learner slow/unavailable/circuit open | Buddy completes normally; no unbounded timeout |
| P10-T06 | compare identical deterministic workflow at L0 on/off | identical plans/actions/approvals; only shadow logs differ |
| P10-T07 | read-only API identity and schema | no operational writes, no raw event leakage |
| P10-T08 | semantic invalid advice (successes>trials, reversed interval, wrong mean, duplicate/unrequested ID) | reject at trusted boundary, no planner access |
| P10-T09 | observer queue unavailable/full/slow/hostile with same fixture | core plan/action hashes, prompt/input, budget, scheduling unchanged; drop metric only; no wait |
| P10-T10 | predecision snapshot/watermark and late/post-decision advice | late excluded from prospective eval; trusted actual strategy linkage, no future leakage |
| P10-T11 | correction after tombstone or reused artifact replay | no resurrection/extra trial; deterministic checksum and counts |
## Owner walkthrough
Seed synthetic dataset, inspect counts and means. Add failures; observe advice score changes. Duplicate an event and verify no change; correct event and compare recalculation. Request unseen task -> abstain. Turn learner off -> normal Buddy run. Turn on -> same plan. Run all prior regressions.
## Stop gate
No L1–L3 activation. No neural fine-tune, RL, agent memory auto-update or policy modification. Demonstrate actual changed statistics from new experiences rather than just retrieval.
## Codex prompt
Implement P10 only. Transparent Beta-binomial strategy learner, corrections, stable versions/snapshots, constrained read-only advice and strict shadow L0. Validate math and no planning influence using P10-T01–T11, all previous gates, evidence/P10-GATE.md; stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P10-T11; preserve prior gate IDs. Report per-requirement evidence and stop.
