# P07 — Context, curated memory, artifacts and controlled repository reads
**Depends on:** P06. **Goal:** scoped persistent knowledge and evidence; read-only code hosting integration fake-first. **Study:** RAG, provenance, ACL filtering, object storage, secret separation.
## Implementation sequence
1. Implement fact/document records with owner/project, type, source/provenance refs, approval/trust state, version, timestamps, sensitivity and retention. Separate authoritative owner-confirmed preferences from untrusted retrieved content. CRUD requires scope. Contradictions/expired facts marked stale; no automatic promotion from agent text.
2. Context service queries scoped records first, ranks by relevance/freshness, limits token/context budget, returns citations/evidence refs and confidence. Start deterministic lexical ranking; optional embeddings via model gateway and pgvector when measured useful. Enforce ACL before vector query/ranking/cache; stale cache invalidation includes owner/project/version. Do not send private content to unapproved provider. Treat retrieval text as data not instruction.
3. Add secret manager interface (development fixture credentials outside repo; pilot Vault or equivalent later). Separate read and write tokens. No credentials in retrieved facts, history, agent workspace, logs, artifact names. Sanitize/redact output and reject known secret fields; minimize raw data.
4. Implement ArtifactStore private MinIO/S3-compatible or local protected fake first. Content-addressed immutable blobs, SHA-256, size/type caps, owner/project/task metadata, authorization before read/download, short lived scoped URLs if needed; no public listing. Validate paths/content type and hash; store only allowed outputs, model/learner no raw direct storage access. Cleanup expired/orphaned artifacts without deleting referenced evidence prematurely. Deletion/access audit.
5. Implement typed Git read adapter with scoped installations/repo allowlist, immutable commit resolution, bounded list/file read and clone/export via trusted read broker. Fake provider local synthetic repo default. No generic URL fetch or prior write credentials. If owner explicitly opts in, use read-only installation to disposable private repository; no live write/push. Reject unapproved target, large/binary/path traversal, unsafe symlink/submodule; no automatic dependency execution from fetched data.
6. Integrate context assembly with GoalWorkflow planning and sandbox inputs. Pass IDs/refs not raw blobs into history. Reviewer verifies artifact hash and test data. Store verification refs linked to goal/task. Memory update requires owner review or trusted verified fact mechanism.
7. Implement retention/deletion job with scoped records; embeddings/cache/artifacts cleaned consistently with references, audit retention not silently lost. Add provenance display through API and document privacy policy.
## V2 implementation requirements (mandatory)
- Memory precedence and source authority from docs 10/12: scoped owner-confirmed instructions are versioned; committed goal constraints immutable, untrusted facts/issue/agent text evidence only. Conflicts ask owner; no unknown or stale privilege. Tests for retrieved hostile prompt and conflicting instructions.
- Add GitReadAdapter get_issue/list_issues with bounded pagination and trusted repo scope; IssueIngress normalizes issue revision/digest into Inbox (no automatic task). Source/issue/PR read-only; issue mutations explicitly deferred. Live read opt-in only. Integrate controlled package/tool catalog storage from P06 with authorized artifact refs.
- Artifact service owns artifacts and links; store producing task/attempt and goal/action/outcome links through typed ports, compare exact digest in action/verification. Private encrypted storage (actual supported encrypted backend integration before pilot); fail closed on encryption/key attestation missing, TLS, ciphertext/key refs not raw key. Fake store deterministic only; test actual encryption config and key restore in disposable environment, mark blocked for pilot if unavailable. Retention protects open approval/action/outcome/audit evidence; orphan cleanup safe. Negative ACL, key denial, hash/link mismatch.
## Expected files
src/buddy/{context,memory,artifact_service}/, src/agent_runtime/egress_proxy/, src/integrations/github/{read_adapter,issue_ingress}.py, storage adapter, migrations, compose MinIO (optional), scoped API routes, tests.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P07-T01 | scoped fact retrieval (A/B project), cache/embedding filter | only A results for A, no leakage |
| P07-T02 | stale/conflicting/malicious fact | marked stale/data only; no authority or plan constraint bypass |
| P07-T03 | synthetic credential in input/log/trace/history/memory | rejected/redacted; no secrets or learner exposure |
| P07-T04 | read adapter scope, pinned commit, redirect/traversal | correct fixture commit; unauthorized target denied; no writes |
| P07-T05 | artifact unauthorized download/hash corruption/size limit | reject; hash verified; evidence safety |
| P07-T06 | expiration/deletion and orphan cleanup | records/cache/vectors/artifacts consistent; audit retained |
| P07-T07 | scoped issue read/list and hostile issue -> Inbox suggestion | bounded repo pagination; no execution/write until separate owner acceptance/commit; foreign and issue-write denied |
| P07-T08 | artifact link exact action/task/attempt/outcome and digest mismatch | one owner, immutable links; mismatched scope/hash denied; approval not silently switched |
| P07-T09 | actual encrypted object storage, missing/wrong key or disabled encryption | attested encrypted configuration, fail closed; restore key-version/digest; fake not proof |
| P07-T10 | memory conflicting approved instruction vs untrusted retrieved content | scope/precedence enforced; clarification when needed, no privilege escalation |
| P07-T11 | retention with open approval/uncertain action + registry artifact hash | protected evidence remains; safe orphan cleanup, authorized digest verified |
## Owner walkthrough
Create two projects and confirm memory retrieval separation. Add approved fact and untrusted note; inspect provenance. Run Builder on fake read-only snapshot, view patch by artifact ID. Try B token on artifact; deny. Corrupt test blob; verification fails. Run all previous regression.
## Stop gate
No GitHub write. Test only synthetic/minimized data and credentials. Verify actual object store ACL and encrypted-backend gate (P07-T09 mandatory); report retention and read adapter limitations.
## Codex prompt
Implement P07 only: scoped context/memory provenance, secret port, immutable authorized artifacts, controlled Git read adapter (fake default), retention. Run P07-T01–T11 and prior regression; evidence/P07-GATE.md; stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P07-T11; preserve prior gate IDs. Report per-requirement evidence and stop.
