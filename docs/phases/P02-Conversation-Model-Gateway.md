# P02 — Conversation, structured intent and model gateway
**Depends on:** P01. **Goal:** owner words -> validated intent draft, not an executable goal. **Study:** LLM structured outputs, schema validation, context windows, budget reservation, model adapters.
## Implement in order
1. Define ConversationMessage, IntentDraft contracts with project scope, intent enum (review_repository, explain, clarify), original owner words reference (scoped), constraints (deploy=false default), goal criteria, ambiguity, confidence hint and version. Model confidence is advisory, not authentication. Never infer permission from prose.
2. Persist conversation and drafts in owned schema. Keep conversation raw data scoped/retention reviewed; store refs in workflows later. Use isolation and ACL on retrieval. A user can revise draft, not mutate committed goals.
3. Implement ModelGateway: route by purpose + trusted caller role/agent ID/version + project data policy; pin two distinct fake provider adapter profiles A/B with deterministic fixtures, malformed JSON, rate-limit and timeout. No provider secret in model messages or logs; trusted adapter reads credentials. Start real provider disabled, require explicit scoped data authorization and config to enable for test.
4. Validate structured outputs using schema, forbid extra keys, length/enum constraints; semantic validation of project/repo scope and allowed intents. One bounded repair call under budget on invalid format; still reject if invalid. Unknown intent/ambiguous target → clarify rather than guess. No tool calls in this phase. Implement inbox summary and typed suggestion, explicit scoped owner ACCEPT -> one intent draft via trusted transaction.
5. Add atomic usage reservation before invoking model; max input/output tokens, deadline, model allowlist, per-goal/draft budget and global concurrency. Reconcile actual charges using provider usage or retain conservative reservation on uncertainty. Backoff only transient errors; fallback profiles must be explicitly allowlisted and meet equal/stricter data restrictions, compatible output and remaining budget. No fallback to unapproved provider.
6. API route POST /intent-drafts, POST /conversations/{id}/messages. Build system prompt with separate owner request and retrieved data; untrusted inbox can be summarized only with data-only mode. Output draft with criteria and scope; owner must commit later P03.
7. Add mock model tests, fixtures, usage logging (purpose, model, latency, token count, reservation, result, not prompts). API errors typed. Document optional live test using synthetic non-sensitive text only if owner enables; no live test required for deterministic gate.
## V2 implementation requirements (mandatory)
- Implement two separate provider profiles/fixtures, route matrix and fallback per doc 12. Server derives agent identity/version; budget reservation records currency and integer minor units; deny unknown role/profile, forged agent ID, unapproved data policy and overbudget. Mock provider-specific usage; optional approved real profile wiring flag off. Same purpose may route Builder vs Reviewer differently.
- Implement data-only inbox summary; separate safe template from owner/system instruction. Suggestion DTO bounded intent/target candidates and source reference; store SUGGESTED. POST /suggestions/{id}/decision accepts explicit owner choice with expected_version and Idempotency-Key: in same trusted transaction Inbox acceptance + Conversation draft with unique source_suggestion_id. Accept response draft ID, not goal/task; duplicate returns same; dismiss terminal; cross-scope/conflict rejected. Owner can review/edit draft later.
- Ensure request/prompt data precedence (docs 10,12): model and retrieved inbox text never grant authority; store original owner words separately from source provenance. Record no secrets/raw message in logs and no unauthorized fallback.
## Expected files
src/buddy/conversation/{schemas,service,routes,repository}.py; src/buddy/model_gateway/{service,ports,routing,budgets}.py; integrations/model_providers/, distinct fake_provider_a and fake_provider_b profiles; inbox suggestion acceptance service; configs/model_routes.*; migrations/test fixtures.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P02-T01 | valid owner request with explicit no deploy | valid draft with constraints; owner words retained scoped |
| P02-T02 | ambiguous repo/intent, invalid JSON/extra keys | clarification or controlled failure, no committed goal |
| P02-T03 | hostile inbox content and malicious model proposal | summary only, no tasks/permission grant |
| P02-T04 | concurrent reservations and overbudget request | no overspend of reserved limit; rejected pre-call |
| P02-T05 | timeout/429/fallback/unapproved provider | bounded attempts, safe error, no data sent to disallowed provider |
| P02-T06 | usage/audit logs inspect | no credentials/raw text; correct model/request counters |
| P02-T07 | unauthorized draft access | rejected, no leaked context |
| P02-T08 | purpose+agent/version route selection across fake profiles A/B | same purpose routes allowed different profile; trusted identity recorded with units/currency |
| P02-T09 | forged caller, unknown route, disallowed data-policy fallback | deny before provider call; no raw data or extra spend |
| P02-T10 | accept suggestion concurrently, replay key, dismiss or foreign actor | one draft and provenance; duplicate same result, conflicts denied; zero goals/workflow/actions |
| P02-T11 | malicious message retained as data, owner edit draft | constraints come from authenticated owner; no silent promotion or tool invocation |
## Owner walkthrough
Submit “review my demo repo, do not deploy.” Inspect draft JSON. Send ambiguous command “fix it” -> clarification. Inject malformed provider response through fixture -> controlled error. Set tiny budget -> rejected before model call. Verify no tool call exists. Rerun P00–P01.
## Stop gate
Any accidental execution or live provider call in default tests is blocker. Record draft schemas and sample responses; do not implement goal commit or planning scheduler until P03.
## Codex prompt
Implement P02 only. Preserve P01 trust separation; build fake-first model gateway, schemas, conversation/intent drafts, atomic budgets and bounded retries. Add P02-T01–T11 with test fixtures, run prior regressions, document responses and evidence in evidence/P02-GATE.md; stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P02-T11; preserve prior gate IDs. Report per-requirement evidence and stop.
