# P14 — Optional isolated research (not part of core Buddy)
**Depends on:** P13 accepted and new owner research authorization. **Goal:** scientifically investigate richer adaptive learning without granting operational authority. **Study:** supervised learning, contextual bandits, continual learning, grounding and structure mapping.
## Scope and implementation
1. Create research/ separate package/environment, synthetic/scrubbed dataset and reproducibility manifest. No operational DB or production credentials; do not alter Buddy policy, action schemas or active planner. Pin research question and hypotheses; no self-modifying code.
2. Train logistic regression or tree model for observed success with context + strategy features; compare static/statistical baseline. Chronological grouped splits, calibration, feature importance, held-out test, uncertainty/coverage. Avoid data leakage and confounding; no causal claims from historical logs. Save candidate artifact, never auto-promote.
3. Contextual bandit simulator: controlled synthetic actions restricted to approved strategies, known propensities, bounded exploration only offline; evaluate expected reward, regret, constraints and sensitivity. For logged-data off-policy evaluation require overlap/known propensities; no production experimentation. Hard security/verification predicates outside reward.
4. Continual learning experiment: sequential context groups, old-task frozen holdout, compare no-replay vs experience replay vs regularization. Measure retention/forgetting, plasticity, data retention/correction/rebuild cost; lightweight PyTorch only if dataset/compute justify. No LLM weight updates required. Grounding/structure mapping: compare known task graph analogies with blinded labels and evidence; do not label “human-like learning” without scientific proof.
5. Optional integrations (Researcher, Comms, standard protocol tools) remain deferred. Design individual capability contracts, trust boundaries, data scope and separate future phase; no arbitrary tool discovery/execution. Future L1–L3 promotion requires explicit new ADR and approval; research results never grant execution authority.
6. Produce experiment report: question, method, code version, data hash, seeds, metrics/uncertainty, confounds, negative results, failure modes, compute cost, comparison and next step. Rollback = remove research deployment, unchanged core.
## V2 implementation requirements (mandatory)
- Explicit exclusions stay unchanged: Researcher/Comms flags off, optional standard-protocol adapters deferred, issue mutations/deploy/merge/general communications disabled, L1–L3 owner-controlled future review only, developmental blueprint outside Buddy. Design research interface only; offline approved datasets, no production DB/secret/operational runtime. New capabilities or trust promotion require separate reviewed ADR and future phase; no implementation in V2.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P14-T01 | reproducible model training on approved dataset | same config/seed results within tolerance; baseline comparison |
| P14-T02 | bandit simulation / propensity and overlap checks | offline only, bounded actions and documented limitations |
| P14-T03 | sequential learning / old-task holdout | forgetting and retention metrics, no safety claims from metric alone |
| P14-T04 | research process attempts core operation | denied by DB/network/identity; no deployment |
| P14-T05 | trust promotion/optional integration activation | unavailable; reviewed design only, new phase required |
| P14-T06 | verify deferred configuration and no privileged paths after research experiment | Researcher/Comms/optional adapters/active trust levels remain disabled; core regression identical |
## Owner walkthrough
Review research question and dataset. Reproduce experiment with frozen seed. Check negative results and uncertainty. Verify core workflow/advice L0 unchanged. Decide whether to commission separate future phase.
## Stop gate
No live experimentation, automatic model deployment, production self-improvement or new privileges. If insufficient data, report not enough evidence and keep baseline.
## Codex prompt
Implement P14 only if explicitly authorized. Separate offline research experiments, reproducible data and evaluation, no changes to core permission or L0 boundary. Run P14-T01–T06 and all prior regression. Record evidence/P14-GATE.md and stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P14-T06; preserve prior gate IDs. Report per-requirement evidence and stop.
