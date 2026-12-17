# P11 — Scientific evaluation, shadow trust and model release gates
**Depends on:** P10. **Goal:** prove learner quality on controlled data; evaluate limitations and rollback. **Study:** chronological splits, calibration, baselines, confounding, drift, model registry.
## Implementation sequence
1. Create versioned synthetic/authorized scrubbed dataset manifests (hash, provenance, consent/scope, time, group, labels, strategy/selector version). Freeze train/validation/holdout chronologically, group similar tasks to avoid leakage, dedup/corrections applied to versioned snapshots. Never tune final holdout; prohibit raw secrets.
2. Implement baseline: static approved heuristic and empirical rate by bucket. Sequential evaluator simulates advice before observation update; no future leakage. Compare only observed executed strategy predictions for observational logs. For strategy superiority use paired offline fixtures with same environment, task, model budget and deterministic verifier; report limits on counterfactuals.
3. Calculate Brier score, binary log loss, calibration bins, coverage vs abstention, per-context slice counts, success/failure labels, p50/p95 latency and cost. Handle missing outcomes explicitly; report confidence intervals (e.g. clustered bootstrap), rare cases and selection bias. No arbitrary target “100% learning.” Fix evaluation criteria before running.
4. Model registry stores candidate/version/data hash/config/environment metrics, approval, status CANDIDATE->SHADOW_ACTIVE/REJECTED/RETIRED. Release gate P11 verifies security correctness, dataset integrity, no L0 plan influence, replay/correction, baseline comparison; insufficient evidence means experimental L0 only or abstain, not production quality claim. Human review approves shadow version only.
5. Build drift checks for task distribution, agent/schema changes, predictive error changes and stale observations. Configure reviewed thresholds on validation; warn/abstain and fallback to prior validated shadow version; no auto-promotion or policy change. Snapshot rollback does not modify Buddy authoritative state.
6. Trust ladder config L0 locked default; attempts to set L1–L3 rejected unless future explicit new ADR + implementation phase. Owner sees recommendations, evaluation report only as diagnostic after execution during L0. Define proposed future research semantics in docs, not executable promotion. Add kill switch independent of planner/executor.
7. Generate evaluation report with dataset hash, commands, split counts, baseline/candidate metrics, failure cases, limitations, recommendation and reproducibility. Re-run with same seed/hash; no fabricated scores if no real observations. Document how owner reviews future candidate.
## V2 implementation requirements (mandatory)
- Evaluate as-of snapshots/watermarks and only actually executed strategy on chronological holdout; exclude late advice trained on post-decision events. Test grouped temporal splits, correction version manifest, snapshot compatibility and reproducible math. Separate offline paired fixture comparison for counterfactuals. Record sample sizes, uncertainty and limitations; no claim of real-world causal improvement.
- L0 regression beyond plan hash: verify identical planner inputs, tokens/budget, scheduling and action approvals with observer on/off/slow/bad advice; measure overhead bounded local metadata only, no critical dependency or shared queue. Candidate cannot change operational config/policy, approval or tools. P11 promotion is shadow candidate version only, not trust level.
## Expected files
src/child_ai/evaluation/, configs/learner.*, evaluations/{datasets,baselines,reports}/, version registry, drift/rollback tests, report script.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P11-T01 | chronological leakage check and L0 no-influence regression | no future data; same plan with/without observer |
| P11-T02 | baseline vs candidate on frozen dataset | reproducible metrics, counts, coverage and limitations |
| P11-T03 | deliberately poisoned/shifted dataset | detection/abstention or failed release gate; no policy impact |
| P11-T04 | bad candidate, restore prior snapshot | reject/rollback; unchanged operational state |
| P11-T05 | attempt trust promotion and forbidden strategy/permission | refused; L0 remains enforced |
| P11-T06 | repeat same hash/seed and correction dataset version | reproducible report, corrected version not silently mixed |
| P11-T07 | post-decision learner watermark/leakage and correction version | late excluded; frozen dataset manifest changes on correction; no silent mixing |
| P11-T08 | L0 no-influence across prompts, route, cost and scheduling (fast/slow/off/hostile observer) | same authoritative decisions/budget/plan/actions; only diagnostics differ |
| P11-T09 | candidate version incompatible with registry/strategy/schema or drift | reject shadow release or abstain; previous validated snapshot unchanged |
## Owner walkthrough
Generate report from toy dataset. Compare metrics to baseline, inspect small samples and abstentions. Insert bad candidate and verify rejection. Restore snapshot, confirm workflow unchanged. Attempt setting L2 -> deny. Run prior gates.
## Stop gate
Report evidence honestly: synthetic accuracy is not real-world improvement; shadow is not causal proof. Do not promote to active learning influence. Any leakage, altered policy or unreviewed candidate release is blocker.
## Codex prompt
Implement P11 only: versioned offline evaluator, baseline/metrics/calibration/coverage, model registry, drift and rollback, L0 lock. Produce real evaluation report using fixtures and P11-T01–T09 plus prior regression, evidence/P11-GATE.md. Stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P11-T09; preserve prior gate IDs. Report per-requirement evidence and stop.
