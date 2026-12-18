# P13 release workflow hardening (local verification)

**Result: the prepare and exact-image verification path worked against a disposable
scratch checkout. No complete P13 release was run or sealed.**

1. Ran `scripts/build_inventory.py prepare <new-candidate-directory>` against the isolated
   ARM64 Docker fixture. Exit 0; all four images built and all four CycloneDX inventories
   were generated. The [candidate manifest](P13-Release-Workflow-Verification/candidate.json)
   records the source, exact local IDs, engine descriptors, and inventory SHA-256 values.
2. Reused those exact prepared artifacts to run
   `tests/test_foundation.py::test_p13_t06_fresh_pinned_images_and_nondestructive_recreate`
   and `tests/security/test_sandbox.py::test_p06_real_independent_calc` with no skips.
   Exit 0, **2 passed in 21.70 seconds**. The gateway and edge were recreated from the same
   running image IDs and a committed synthetic goal survived. The independent sandbox
   test ran the pinned Builder and Reviewer on the same sandbox image under test.
3. Ran the synthetic report and seal integrity tests, excluding the real scan gate:
   **6 passed in 1.78 seconds**. They cover valid report shape, missing or mismatched
   source/inventory/scan observations, wrong sandbox execution, and prepared input reuse.
   Full mypy (215 input files), package checks (152 mandatory checkpoints), and
   `git diff --check` passed after adding the final hash requirements.

The scratch checkout predates the separately reviewed edge repin and the latest seal
parser changes. Its source, runtime IDs, and inventories are workflow evidence only,
not a current security report, deployment signoff, or input suitable for another build.
No missing or severe findings were waived. Only the four dedicated preparation tags
were removed after verification.
