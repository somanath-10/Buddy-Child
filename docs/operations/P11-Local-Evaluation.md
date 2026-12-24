# P11: Reproduce the synthetic evaluation

This is an offline shadow-model evaluation, not a production recommendation or causal study.
No operational data, live repositories, personal identifiers, or model-provider calls enter the
fixture. The 240 synthetic decisions are grouped and split chronologically into 90 training,
60 validation, and 90 holdout rows. Groups never span splits.

## Reproduce the run

Run from the checkout with the project environment. Regeneration writes to a separate
directory so the checked-in freeze stays intact.

~~~sh
mkdir -p /tmp/buddy-p11-replay
python scripts/build_evaluation_fixture.py --output-dir /tmp/buddy-p11-replay
python scripts/run_evaluation.py \
  --dataset evaluations/datasets/synthetic-v1.json \
  --sha256-file evaluations/datasets/synthetic-v1.sha256 \
  --output /tmp/buddy-p11-replay/report-v1.json \
  --paired-output /tmp/buddy-p11-replay/paired.json \
  --drift-output /tmp/buddy-p11-replay/drift-v1.json
python scripts/run_evaluation.py \
  --dataset evaluations/datasets/synthetic-v2.json \
  --sha256-file evaluations/datasets/synthetic-v2.sha256 \
  --parent-dataset evaluations/datasets/synthetic-v1.json \
  --parent-sha256-file evaluations/datasets/synthetic-v1.sha256 \
  --output /tmp/buddy-p11-replay/report-v2.json \
  --drift-output /tmp/buddy-p11-replay/drift-v2.json
cmp evaluations/reports/synthetic-v1.json /tmp/buddy-p11-replay/report-v1.json
cmp evaluations/reports/synthetic-v2.json /tmp/buddy-p11-replay/report-v2.json
cmp evaluations/baselines/paired-fixture-v1.json /tmp/buddy-p11-replay/paired.json
cmp evaluations/reports/drift-v1.json /tmp/buddy-p11-replay/drift-v1.json
cmp evaluations/reports/drift-v2.json /tmp/buddy-p11-replay/drift-v2.json
~~~

The second revision appends one correction after the original freeze. It changes the
independently pinned dataset and report hashes; it does not mix data with the initial version
or rewrite what the learner could know at an earlier decision. The CLI refuses a correction
revision without its independently checked parent.

### Cross-platform report precision

The report format is `p11_prequential_v2`; dataset revisions are independent of evaluator
versions. Apple and Linux math libraries can disagree in the last bit of binary log loss.
The evaluator converts the clipped binary64 probability exactly to decimal, uses a fixed
128-digit, round-half-even decimal context for the complement and natural logarithm, then
converts the log once back to binary64. The permitted clipping range starts at 10⁻¹⁵,
so the decimal complement is exact at this precision. Existing aggregates, bootstrap
intervals, release thresholds and serialization retain full binary64 precision. In particular,
we do **not** round a displayed interval before applying the registry's integer-ppm screen.

Both the CLI and registry hash that same full-precision report. The v2 report has a new
digest; existing reviewed evidence and pinned dataset bytes are not rewritten. A pending
candidate from an older evaluator must be staged and reviewed again under the current tool
fingerprint. The strict byte-for-byte comparisons above still apply.

## What this run shows

For v1, the holdout had 86 scorable binary labels: 63 successes and 23 failures. Two rows were
diagnostic exclusions and two had no label. All three models scored the same 86 observed-strategy
outcomes. Lower Brier and log loss are better.

| Model | Brier | Binary log loss |
|---|---:|---:|
| Fixed static probability (0.5) | 0.2500 | 0.6931 |
| Historical empirical bucket rate | 0.1973 | 0.5842 |
| Beta candidate | 0.1961 | 0.5799 |

The candidate-minus-empirical Brier difference was about −0.0012, with a 95% cluster bootstrap
interval of approximately [−0.0030, +0.0005]. This crosses zero. The fixture does not support a
claim that the candidate beats the empirical baseline in the real world. The fixed static
heuristic’s coverage and matches are diagnostic, not outcomes for unexecuted strategies.
Per-context counts, calibration bins, coverage, and uncertainty are available in the canonical
reports. The reported p50/p95 latency and cost are generated fixture fields, not measured service
performance.

The separate paired arithmetic check runs both fixed strategies on identical cases with the
same deterministic verifier and check budget. Both passed all 23 eligible pairs; one deliberately
indistinguishable pair was excluded. This is not a counterfactual estimate for the observational
dataset, and neither strategy performed a real operation.

The two validation-frozen drift checks return CLEAR for these toy datasets. CLEAR is not
approval or a quality claim. The frozen policy is recorded in
[the evaluation policy](../../configs/learner.evaluation.json). `scripts/run_evaluation.py`
refuses to run if that file differs from the thresholds compiled into the learner. The file
records the policy; editing it cannot loosen a gate.
Its release tolerances (upper confidence bound up to +0.02 Brier and +0.05 log loss against
the baselines, with small minimum samples) are screening limits for this synthetic L0 stage
only. The owner keeps them for L0; they must be tightened, which changes the policy digest,
before any L1 or higher learner influences decisions.

## Release and stop controls

Staging or evaluating a candidate does not activate it. A reviewed shadow-only version is
bound to exact data and model digests. Drift, incompatible versions, late data, or a later
correction/tombstone can require abstention or make a candidate ineligible. Rollback changes
only the learner’s released shadow snapshot. Buddy planning, approvals, scheduling, and action
authority remain independent. L1–L3 are disabled.

The local registry uses distinct roles for candidate staging and review. Operators may stage
with `python -m child_ai.snapshots --stage --stream <approved-opaque-fixture-stream>` and submit
a candidate using `python -m child_ai.release_registry <version> --dataset <file> --dataset-sha256 <digest>`.
Corrected datasets also require the independently pinned parent. The dataset must rebuild the
staged model's exact counts at its watermark; otherwise the candidate is rejected as
`snapshot_mismatch`. Candidates recorded before migration 0005 must be submitted again. Review is separate and checks
the exact candidate digest and generation; the supplied toy report does not activate anything.
An authorized local operator may stop shadow observation through the Buddy
`buddy_shadow_operator` database role without stopping the workflow or changing its permissions.

A separate reviewer decides with this command. It is a dry run unless `--apply` is given:

~~~sh
python -m child_ai.review_release <candidate-id> --evidence-digest <sha256> \
  --operation approve --approval-id <uuid> --expected-generation <n>
~~~
