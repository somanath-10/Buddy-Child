# Phase P__ acceptance report
Date: __________ | branch: __________ | tested commit: __________
Owner acceptance: PENDING / ACCEPTED / REJECTED (owner only)
Prior accepted phase: _________
## Scope and changes
- What changed:
- Paths/modules/migrations:
- Decisions/ADR deviations:
- What was deliberately not implemented:
## Environment
OS/hardware, pinned versions, services, fake vs live config (redacted):
## Tests (one row per gate ID and previous regression)
| ID + source/closure requirements | Command + tests collected/run | Exit | PASS / FAIL / BLOCKED / NOT RUN | Observed actual result and evidence path |
|---|---|---|---|---|
| | | | | |
Required: reference traceability/gates.json; every mandatory phase + prior regression ID must have evidence. P08-T06 optional live (flag stays disabled if untested); P14 optional as a whole.
## Manual walkthrough
Steps performed, observations, IDs/hashes, results:
## Security and failure handling
Trust boundaries, negative cases, state/count proof, secrets scan:
## Performance (when relevant)
Dataset/hardware, latency/throughput, targets vs actual:
## Known gaps and risks
Severity, reproduction, remediation, owner decision:
## Rollback and recovery
Code, schema compatibility, data/ledger retention, cleanup; actual tested steps:
## Gate decision
Mandatory checks all passed? Prior regression passed? Owner verified? If any critical failure or mandatory check not run: BLOCKED. No next phase until explicit owner acceptance.
