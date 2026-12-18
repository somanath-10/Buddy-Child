# P07 memory, encrypted artifacts, and controlled reads gate report

**17 December 2026 | Local gate: PASS | Progression: owner-approved on required checks.**
P06 passed. Tested local working tree on base `96ffe1cb69fda3e232d653981457ed8830aad614`; source/test/contract SHA-256
`163030f6d0754fee76779ec9c758c4dc30fd7be6824e0169ee7c7f880e9c7de0`. No commits, pushes, live GitHub, hosted CI, or deployment.

## Scope and code

- Scoped, versioned memory and local lexical context. Approved instructions and untrusted records
  retain separate provenance. Scope and expiry are checked before ranking, with provenance refs
  and revalidation at workflow admission and completion. Conflicts require clarification rather
  than changing immutable goal constraints. Credential patterns are rejected/redacted in known
  synthetic cases; this is not a general secret detector.
- Private artifacts with exact input/result/action/attempt digest bindings, immutable links and
  bounded retention. Owner authorization is checked before and after a read. No arbitrary raw
  storage key or download URL. Unresolved actions and required evidence block removal. The P06
  patch bytes and the P05 canonical verification preimage remain distinct.
- Actual loopback TLS MinIO with application AES-256-GCM before storage, authenticated metadata
  binding, separately scoped short-lived read/write credentials, a reader-only gateway adapter
  and versioned fixture keys. Object ciphertext was inspected and independently decrypted.
  Wrong/missing keys and invalid mode/digest/tamper are denied. Two versions restored in a fresh
  disposable TLS process. Project ACL is in the application, not a claim about per-project IAM,
  server-side SSE, or a production KMS.
- Closed synthetic commit, file, pull request and issue reads. Trusted issue ingestion supplies
  only untrusted Inbox data with scoped revisions and digest; there is no automatic action or
  unapproved goal from issue read or arrival. Write operations are denied.
- Opt-in workflow binds context refs and the required artifact backend mode. Restart cannot silently
  downgrade encryption or skip artifact proof. Verified patch bytes are staged outside of domain
  locks and linked only by the exact verified task result. An active scoped approval is not released
  for dispatch until its exact artifact has been authenticated and current bindings rechecked.
- Code includes P07 migration/roles and grants, memory, context, artifact service, MinIO/key port,
  synthetic source reads, workflow integration, API contract, and per-gate regression tests.
  Historical P01 OpenAPI remains an exact match after current issue support.

## Executed verification

Mac ARM64 with real disposable PostgreSQL, Temporal, sealed P06 Docker fixture and local TLS
MinIO. Data, keys, scopes and provider credentials were synthetic.

| Check | Result |
|---|---|
| Ruff, strict mypy, pinned dependency lock, contract and whitespace checks | Exit 0 |
| Linux workflow syntax with pinned MinIO release source | actionlint passed locally; hosted CI not run |
| `python scripts/run_gates.py regression P07 --output-dir <temporary>` | Exit 0; 270 gate tests passed in 281.31 s across all 85 mandatory checkpoints. All 11 supplementary tests passed separately; 281 distinct tests total. |

| Gate | Requirements | Tests passed/collected | Result |
|---|---|---:|---|
| [P00-T01](P07/P00-T01.json) | R7_4.01 | 1/1 | PASS |
| [P00-T02](P07/P00-T02.json) | R7_3.01 | 1/1 | PASS |
| [P00-T03](P07/P00-T03.json) | R2_7.06, R4_5.01, R6_6.01, K06 | 10/10 | PASS |
| [P00-T04](P07/P00-T04.json) | ENG-P00-T04 | 1/1 | PASS |
| [P00-T05](P07/P00-T05.json) | ENG-P00-T05 | 1/1 | PASS |
| [P00-T06](P07/P00-T06.json) | ENG-P00-T06 | 1/1 | PASS |
| [P00-T07](P07/P00-T07.json) | R2_8.06, R2_9.01, R5_1.01, F04 | 2/2 | PASS |
| [P00-T08](P07/P00-T08.json) | R2_9.01, R2_9.02, F10 | 2/2 | PASS |
| [P00-T09](P07/P00-T09.json) | R7_3.01, K06, X05 | 1/1 | PASS |
| [P01-T01](P07/P01-T01.json) | R1_4.01, K01 | 1/1 | PASS |
| [P01-T02](P07/P01-T02.json) | R1_4.02 | 2/2 | PASS |
| [P01-T03](P07/P01-T03.json) | R1_4.01, R1_5.03, F08 | 1/1 | PASS |
| [P01-T04](P07/P01-T04.json) | R1_3.01, R1_3.02, R1_4.03, K01 | 3/3 | PASS |
| [P01-T05](P07/P01-T05.json) | R1_5.04, R2_4.01, R2_4.03 | 2/2 | PASS |
| [P01-T06](P07/P01-T06.json) | R2_4.02 | 1/1 | PASS |
| [P01-T07](P07/P01-T07.json) | R7_2.01 | 1/1 | PASS |
| [P01-T08](P07/P01-T08.json) | R1_4.01, R1_5.01, R2_4.03, F08 | 1/1 | PASS |
| [P01-T09](P07/P01-T09.json) | R1_4.01, R1_5.02, R2_4.03, F08 | 1/1 | PASS |
| [P01-T10](P07/P01-T10.json) | R1_4.02, R1_5.01, F08 | 1/1 | PASS |
| [P01-T11](P07/P01-T11.json) | R2_4.02, F01 | 2/2 | PASS |
| [P02-T01](P07/P02-T01.json) | R2_1.01, R2_2.02 | 1/1 | PASS |
| [P02-T02](P07/P02-T02.json) | R2_1.03, R2_2.02 | 2/2 | PASS |
| [P02-T03](P07/P02-T03.json) | R1_5.04, R2_4.01 | 2/2 | PASS |
| [P02-T04](P07/P02-T04.json) | R2_10.02, R5_1.08, F11 | 1/1 | PASS |
| [P02-T05](P07/P02-T05.json) | R2_10.03, R4_1.01 | 1/1 | PASS |
| [P02-T06](P07/P02-T06.json) | R2_10.04, R5_1.08, R7_2.01 | 1/1 | PASS |
| [P02-T07](P07/P02-T07.json) | R2_1.03, R2_3.03 | 1/1 | PASS |
| [P02-T08](P07/P02-T08.json) | R2_1.02, R2_10.01, R2_10.02, R2_10.04, R4_1.01, R5_1.08, F11, F14 | 1/1 | PASS |
| [P02-T09](P07/P02-T09.json) | R2_10.01, R2_10.03, R4_1.01, F11 | 1/1 | PASS |
| [P02-T10](P07/P02-T10.json) | R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P02-T11](P07/P02-T11.json) | R1_5.04, R2_2.03, R2_4.01, F08, X03 | 2/2 | PASS |
| [P03-T01](P07/P03-T01.json) | R2_2.02, R2_6.01, R2_6.02, R2_6.05 | 3/3 | PASS |
| [P03-T02](P07/P03-T02.json) | R2_6.03, R2_7.03 | 7/7 | PASS |
| [P03-T03](P07/P03-T03.json) | R2_2.01, R5_1.02 | 1/1 | PASS |
| [P03-T04](P07/P03-T04.json) | R2_2.04, R5_1.02, R5_1.03 | 2/2 | PASS |
| [P03-T05](P07/P03-T05.json) | R2_6.04, R2_7.01, R2_7.05, R2_7.06, R7_2.02 | 2/2 | PASS |
| [P03-T06](P07/P03-T06.json) | R2_6.03, R2_7.02, R2_7.04 | 2/2 | PASS |
| [P03-T07](P07/P03-T07.json) | R2_2.01, R2_2.03, R2_4.02, F01 | 1/1 | PASS |
| [P03-T08](P07/P03-T08.json) | R2_6.02, R2_6.03, R2_7.01, F05, X05 | 10/10 | PASS |
| [P03-T09](P07/P03-T09.json) | R2_6.05, X02 | 3/3 | PASS |
| [P04-T01](P07/P04-T01.json) | R2_6.01, R2_6.05, R2_8.01, K02 | 3/3 | PASS |
| [P04-T02](P07/P04-T02.json) | R2_8.02, R2_8.05, R5_1.04, K05 | 1/1 | PASS |
| [P04-T03](P07/P04-T03.json) | R2_6.07, R2_8.04 | 7/7 | PASS |
| [P04-T04](P07/P04-T04.json) | R2_6.08, R2_8.03 | 3/3 | PASS |
| [P04-T05](P07/P04-T05.json) | R2_2.04, R2_6.09, R2_8.02, R3_1.01, R5_1.03 | 8/8 | PASS |
| [P04-T06](P07/P04-T06.json) | R2_8.01, R2_8.05, R2_9.03, R5_1.04, K02 | 18/18 | PASS |
| [P04-T07](P07/P04-T07.json) | R2_1.03, R2_5.01, R2_6.08, R2_8.03, F02, F09 | 1/1 | PASS |
| [P04-T08](P07/P04-T08.json) | R2_6.08, R2_8.03, R2_8.04, F02 | 6/6 | PASS |
| [P04-T09](P07/P04-T09.json) | R2_6.06, X02 | 5/5 | PASS |
| [P04-T10](P07/P04-T10.json) | R2_8.06, R2_9.02, R2_9.03, F10 | 2/2 | PASS |
| [P04-T11](P07/P04-T11.json) | R2_6.06, R2_8.06, K02, X01 | 2/2 | PASS |
| [P04-T12](P07/P04-T12.json) | R2_6.09, F02, F07 | 11/11 | PASS |
| [P05-T01](P07/P05-T01.json) | R2_11.02, R5_1.05, R7_2.02 | 9/9 | PASS |
| [P05-T02](P07/P05-T02.json) | R2_6.08, R2_11.01, R2_11.03, R2_12.01, R5_1.05 | 5/5 | PASS |
| [P05-T03](P07/P05-T03.json) | R2_11.03, R2_12.01 | 11/11 | PASS |
| [P05-T04](P07/P05-T04.json) | R2_12.02, R5_1.06 | 4/4 | PASS |
| [P05-T05](P07/P05-T05.json) | R2_6.07, R2_12.03, K05 | 5/5 | PASS |
| [P05-T06](P07/P05-T06.json) | R2_6.07, R2_12.03 | 8/8 | PASS |
| [P05-T07](P07/P05-T07.json) | R2_12.04, R5_2.01, K03 | 9/9 | PASS |
| [P05-T08](P07/P05-T08.json) | R2_8.04, R2_11.02, R2_12.01, K03, F07 | 5/5 | PASS |
| [P05-T09](P07/P05-T09.json) | R2_11.01, R2_12.02, R5_1.06, F07, F14 | 13/13 | PASS |
| [P05-T10](P07/P05-T10.json) | R2_12.03, R7_2.02, F07 | 8/8 | PASS |
| [P05-T11](P07/P05-T11.json) | R2_6.07, X01 | 3/3 | PASS |
| [P05-T12](P07/P05-T12.json) | R2_6.08, R2_11.03, R2_12.04, R5_1.05, K03, F02 | 12/12 | PASS |
| [P06-T01](P07/P06-T01.json) | R2_6.06, R2_7.05, R3_1.03, R3_2.01, R5_3.02 | 4/4 | PASS |
| [P06-T02](P07/P06-T02.json) | R2_7.02, R2_7.05, R3_2.01 | 5/5 | PASS |
| [P06-T03](P07/P06-T03.json) | R3_1.03, R3_2.01 | 5/5 | PASS |
| [P06-T04](P07/P06-T04.json) | R3_2.02, R3_3.01, R4_4.02 | 4/4 | PASS |
| [P06-T05](P07/P06-T05.json) | R2_7.04, R2_8.02, R3_1.01, R3_1.02, R3_1.03, R3_2.03, R3_2.04 | 10/10 | PASS |
| [P06-T06](P07/P06-T06.json) | ENG-P06-T06 | 10/10 | PASS |
| [P06-T07](P07/P06-T07.json) | R3_3.01, R4_4.01, F13 | 2/2 | PASS |
| [P06-T08](P07/P06-T08.json) | R3_3.02, R4_4.02, F13 | 7/7 | PASS |
| [P06-T09](P07/P06-T09.json) | R2_7.03, R2_8.02, R3_1.01, R3_2.04, R5_1.01, R5_1.03, F04, F05 | 25/25 | PASS |
| [P06-T10](P07/P06-T10.json) | R2_6.04, R2_7.02, R2_10.01, F11 | 6/6 | PASS |
| [P07-T01](P07/P07-T01.json) | R2_3.01, R2_3.02, R2_3.03 | 2/2 | PASS |
| [P07-T02](P07/P07-T02.json) | R2_3.01, R2_3.02 | 3/3 | PASS |
| [P07-T03](P07/P07-T03.json) | R2_3.04, R5_1.04, R5_2.01 | 3/3 | PASS |
| [P07-T04](P07/P07-T04.json) | R3_3.01, R3_3.02, R4_3.01 | 2/2 | PASS |
| [P07-T05](P07/P07-T05.json) | R5_3.01 | 4/4 | PASS |
| [P07-T06](P07/P07-T06.json) | R2_3.02, R5_3.03 | 3/3 | PASS |
| [P07-T07](P07/P07-T07.json) | R2_4.03, R4_3.02, F12 | 3/3 | PASS |
| [P07-T08](P07/P07-T08.json) | R5_3.02, F04, F14 | 10/10 | PASS |
| [P07-T09](P07/P07-T09.json) | R5_3.01, F14 | 8/8 | PASS |
| [P07-T10](P07/P07-T10.json) | R2_3.01, X03 | 4/4 | PASS |
| [P07-T11](P07/P07-T11.json) | R4_4.01, R5_3.03, F13, F14 | 4/4 | PASS |

## Walkthrough and limits

A real isolated P06 Builder/Reviewer workflow stored its exact encrypted synthetic patch; owner A
read matching bytes, owner B received 404, and replay excluded raw bytes, text and fixture storage
credentials from workflow history. Tests exercised altered/corrupted blobs, stale context,
duplicate issue events, missing backend on restart, same-attempt lineage, and expiry/retention.
Only local encrypted fixture configuration is verified.

See the [P07 local walkthrough](../docs/operations/P07-Local-Memory-Artifacts.md).
A manually triggered bounded fixture sweep preserves linked/held evidence. A late write to a
tombstoned key cannot be linked or returned. Production still needs a lifecycle sweep for bytes
that arrive beyond the local grace, and a reviewed coordinated restore with key history.
There is no automatic live repository read, notification, production cleanup job, or deployment.
