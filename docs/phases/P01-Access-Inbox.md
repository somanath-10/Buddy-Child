# P01 — Access, identity and untrusted inbox
**Depends on:** P00 accepted. **Goal:** establish trusted owner context and data-only ingress. **Study:** authn/authz, IDOR, replay protection, gateway, rate limiting.
## Implementation sequence
1. Add identity/project/membership tables and migration. Use generated internal subject; verify external identifier/session. For local testing only seed owner + separate project and identity, explicit dev flag. Use OIDC-compatible auth port; pilot must use verified provider tokens (signature, issuer, audience, expiry) or secure session; no header-based spoofing. Cookie sessions require CSRF and secure settings.
2. Gateway middleware parses actor, checks limits, adds correlation ID; no owner_id trust from request. Authorization service `require_project(actor,project_id,permission)` used in every route/repository query. Separate scopes even in single-owner pilot. Limit body size, content types, JSON validation, rate per actor/IP; fail closed for protected operations.
3. Edge proxy local config: TLS termination for pilot, trusted forwarded headers only, explicit origins, no direct public internal ports, auth errors consistent. Do not pretend dev HTTP equals production TLS.
4. Webhook adapter verifies raw-body signature using provider-specific algorithm, timestamps/nonce when supported, constant-time compare, accepted type, bounded size. Unique provider event ID + project-scoped mapping from trusted config; never trust sender-supplied project. Redact logs.
5. Inbox repository persists untrusted event data via reference, digest, status, received_at. Duplicate same content returns same result; conflicting duplicate quarantined and audited. Inbox data can be viewed/dismissed; P01 scaffolds suggestion state; P02 implements summary, owner accept -> intent draft only, P03 explicit commit. No tasks, workflow starts or tool calls from ingress.
6. Define routes GET /me, /projects, /inbox and POST /webhooks/{provider}, /inbox/{id}/review. Include trusted adapter envelope ports (email, messaging, webhook). Return cursor paginated records; no privileged action route. Add audit envelope (who/scope/what/when/result) with redaction.
7. Add integration fixtures A and B (different project scopes), synthetic malicious webhook, replay and oversized bodies. Extend migration, authz tests and docs. No actual provider account required.
## V2 implementation requirements (mandatory)
- Implement distinct normalized WebhookIngress, EmailIngress, MessagingIngress fake adapters per doc 12. Resolve mailbox/chat/provider mapping to project in trusted config, verification computed server-side. Signature/validated polling metadata, sender spoofing, content bounds/attachment metadata only, no URLs/tools/replies. Same dedup across normalized envelopes; legitimate updates use explicit external event revision. Reject cross-project mapping and same ID/different body.
- Add inbox/suggestion state skeleton NEW -> SUMMARIZED -> SUGGESTED -> ACCEPTED/DISMISSED. P01 accepts review/dismiss only; accept-to-draft capability not yet enabled, no fake accepted state. P02 implements transactional accept.
- Record source_digest/source_ref, source account and project; user review actor/version, scoped evidence and retention. API status explicit 202 inbox-only, typed error for unsupported channel/missing mapping. Configured live adapters disabled.
## Expected change set
src/buddy/{identity,gateway,inbox}/, src/integrations/ingress/{email,messaging,webhook}/, common/actor.py, migrations, infrastructure/proxy/, tests/security/test_access.py, test_webhook.py, API docs.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P01-T01 | Missing, expired, wrong-audience, spoofed identity | 401/403; body owner_id ignored/rejected |
| P01-T02 | Owner A requests B records and guessed IDs | no data; IDOR negative test |
| P01-T03 | Invalid signature, replay and changed duplicate webhook | rejected or quarantined; one legitimate inbox row |
| P01-T04 | rate/size limits, proxy forwarding, insecure pilot flag | 429/413 and no backend work; pilot rejects config |
| P01-T05 | signed malicious text asks to execute command/upload | one inbox record; zero goals/tasks/tools/actions |
| P01-T06 | owner reviews suggestion | review/suggestion record only; no executable goal; accept capability disabled until P02 |
| P01-T07 | audit and redaction | evidence without token or raw private text |
| P01-T08 | valid, duplicate and hostile synthetic email channel | one scoped inbox row, no tool/goal, unverified/spoofed sender rejected or remains untrusted; no automatic reply |
| P01-T09 | valid/invalid foreign channel messaging and replay | one valid inbox event; wrong channel/replay/collision denied/quarantined; zero actions |
| P01-T10 | oversized attachment/link content and cross-scope inbox review | metadata only; no fetch/execution; deny foreign access |
| P01-T11 | suggestion state/dismiss and accept-before-P02 | one immutable review state; dismissed terminal; accept not enabled; no draft/goal |
## Owner walkthrough
With fake fixtures log in as A, see only project A. Send valid synthetic webhook twice, see one record. Change signature -> rejected. Review malicious message; confirm no workflow exists. Switch to B and verify no A access. Run all P00 tests.
## Stop gate
Auth bypass, cross-scope leakage, signature error or webhook-triggered work = critical blocker. No real public webhook deployment. Rollback migration using tested strategy; retain audit if non-disposable.
## Codex prompt
Implement only P01 per this file and prior accepted P00. Enforce actor/scope, dev-only fake auth, verified webhook ingress and data-only inbox. Run P01-T01–T11 plus all prior regression. Report exact commands, scope tests and no external effects in evidence/P01-GATE.md. Stop for owner gate.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P01-T11; preserve prior gate IDs. Report per-requirement evidence and stop.
