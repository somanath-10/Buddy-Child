# P06 — Agent Runner, Builder, Reviewer and sandbox
**Depends on:** P05. **Goal:** actual bounded local task execution on synthetic fixtures only. **Study:** agent tool loops, process isolation, resource controls, egress, independent verification.
## Implementation sequence
1. Define RunTaskSpec and RunResult contracts: task/attempt/fence, registry version, input refs, allowed tool IDs, max turns, timeout, resource ceilings; result status, artifact refs/hashes, tests evidence, proposed actions only. No raw credential/state access. Registry Builder active, reviewer read-only.
2. Build sandbox manager with pinned image and task-scoped workspace, unprivileged user, read-only root filesystem, capability drop/no new privileges, seccomp, isolated PID/network, memory/CPU/disk/process limits, capped output, timeout/cleanup. No host credentials/mounts/docker socket. Runner itself holds narrowly scoped launch permission; sandbox never controls container engine. For hostile code require reviewed stronger isolation (gVisor/microVM or equivalent). Until that gate, use owned synthetic fixture on disposable host.
3. Runner task claim/fence integrated with Activity attempt. Heartbeats during execution, check cancellation/deadlines; terminate process tree, cleanup workspace, retain only approved artifact bytes. On restart reaper discovers expired attempt sandboxes via trusted metadata, terminates stale instance before promoting another. Reject stale result.
4. Typed tool registry: read scoped file, list scoped files, apply bounded patch in workspace, run predefined fixture test CommandSpec (argv allowlist, no host shell). Validate path canonicalization including symlinks and traversal; output size and file count caps. Tool decision locally enforces capabilities and scope. Model produces a request, not a process command. Use fake model scripted loop first, capped turns and costs, no direct model key in sandbox.
5. Egress default deny all network. Read broker exposes only typed package/fixture reads, forbids private hosts, arbitrary URLs, upload and redirects outside scope. In this phase use local dependency mirror/fixtures and no live access. Explicitly test network controls outside sandbox, not just tool allowlists.
6. Builder produces patch and test evidence for synthetic small Python repo; separate verification runner runs deterministic baseline/post tests and validates hash, path, expected outputs. Reviewer has read-only copy/artifacts, cannot patch or publish. Model review optional corroboration, never sole evidence.
7. Supervisor dispatches registry-pinned runtime task via Activities, verifies results, records evidence. External action proposals remain fake-only through P05. No researcher/comms, shell on host or arbitrary install.
## V2 implementation requirements (mandatory)
- Runtime obtains immutable RunTaskSpec with logical work ID, selected strategy ref/version, trusted registry profile version, attempt/fence, resource/operation limits; result through Tasks report port (Tasks sole attempt writer). Runner heartbeats via typed command; no direct task table writes. Reviewer only read-only evidence; trusted Verification computes outcome separately. Validate expected version/fence and strategy binding; stale/malicious result rejected.
- Implement external PackageRegistry and ToolCatalog read adapters separate from internal capability IDs, approved catalog namespace/name/exact version/digest/metadata bounds and operation metadata/get_artifact. Use local fixtures with typed request, verify digest before storing; no arbitrary URLs, write, dynamic activation or install. Tool catalog record is untrusted metadata only. Broker controlled read; network tests physical deny.
- Route builder/reviewer through model gateway trusted role/version; no provider token in sandbox. Inject invalid model output, unknown tool/version and resource/time caps. Pin image and tool manifest, read evidence; track input hash and environment for independent verification. Distinct sandbox/workspace per attempt and logical goal.
## Expected files
src/agent_runtime/{runner,sandbox,egress_proxy,tools,agents}/, src/integrations/catalogs/{package,tool}/, infrastructure/sandbox-images/, configs/capabilities.*, verification/, tests/fixtures/demo_repo/, tests/security/test_sandbox.py, tests/chaos/test_runner.py.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P06-T01 | Builder modifies synthetic repo and tests | patch hash, test evidence, no host mutation |
| P06-T02 | Reviewer tries write/forbidden tool | denied at filesystem + tool interface; evidence independent |
| P06-T03 | path escape, symlink, host mount/socket/secret access fixture | denied, no host file leaked |
| P06-T04 | direct network/DNS/private IP, arbitrary upload and unauthorized dependency read | denied outside allowlisted read; no external write |
| P06-T05 | CPU/memory/output/time/loop limits, cancel, worker crash | process terminated, cleanup, stale result rejected |
| P06-T06 | invalid test result/test failure and malicious repo text | no false pass; no unauthorized effect |
| P06-T07 | tool/package catalog positive metadata and artifact fetch | approved exact version/digest retrieved via broker; no activation or install |
| P06-T08 | tampered/oversize/disallowed catalog and write/activation attempt | reject before exposing bytes; zero external write/tool enable; direct network denied |
| P06-T09 | runner tries direct DB task write; stale/fabricated strategy or evidence | DB denies, Tasks result port fence/binding checks; no fake verified outcome |
| P06-T10 | Builder/Reviewer role routes and tool scope | different allowed profiles, wrong role route denied; reviewer remains read-only |
## Owner walkthrough
Run fixture optimization. Compare patch content and before/after tests. Try synthetic malicious instruction in README and confirm no protected action. Attempt denied network and path access in harmless fixture; observe rejection. Cancel a long-running bounded fixture and inspect cleanup. Run P00–P05 regression.
## Stop gate
Sandbox security tests must use safe owned synthetic inputs; no actual hostile public code. Failure means keep runtime disabled beyond fixtures, not loosen restrictions. Report sandbox limitations and OS/profile; do not claim perfect isolation.
## Codex prompt
Implement P06 only with synthetic fixture Builder/Reviewer, bounded typed tool loop and isolated runtime. Enforce network and filesystem limits physically and at tool boundary. Run P06-T01–T10 and previous regression. Record actual sandbox profile/limitations and evidence/P06-GATE.md; stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P06-T10; preserve prior gate IDs. Report per-requirement evidence and stop.
