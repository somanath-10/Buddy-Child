# P12 — Owner console, mobile voice, approvals and notifications
**Depends on:** P11. **Goal:** human-facing control and transparency, no new authority. **Study:** API-first frontend, state projections, accessibility, voice ambiguity, push delivery.
## Implementation sequence
1. React/TypeScript/Vite app under apps/web-console. Route layout: sign in, project switch, conversation/draft, goals list/detail, plan/task timeline, artifacts/verification, approvals queue, inbox, settings/audit, learning summary (L0 observations after execution). Do not expose service credentials, internal endpoints or raw sensitive traces. Use API client types generated or checked from OpenAPI. No fabricated dashboard values.
2. Implement error/loading/empty states, scoped pagination, polling or SSE with reconnect cursor and fallback, updated_at to mark stale. On mutations use idempotency key and optimistic expected_version; server owns state. No optimistic approval success before server response. Render artifacts/diffs as escaped text, CSP, CSRF appropriate for auth.
3. Approval screen shows exact action type, immutable target/repo/commit, diff/artifact refs, hash, requested scope, expiry, risks, policy decision and unavoidable partial effects. Confirm explicit approval/decline/revoke using authenticated UI; require reauth for protected changes as policy. Never approval by voice/transcript, link click alone or inbox sender. Handle expired/conflicting approvals; refresh before confirmation.
4. Add mobile app Expo: secure storage of session token, least permissions; voice recording opt-in, cancel and transcription provider adapter. Voice -> transcript -> read-back (display or consented speech synthesis) and confirmation of goal draft; never automatic commit/approval. Default local fake transcript. Actual speech service only with consent to audio handling and data scope; do not retain audio beyond purpose. Mobile approval UI same exact-action preview.
5. Notifier uses transactionally recorded notification outbox for pending owner decisions, workflow completion/failure and updates. Dedup by notification purpose+subject+version, bounded retry and channel adapter; fake default. Push payload minimal opaque goal/action reference, no sensitive patch/title/approval token. Click opens authenticated UI; notification never changes state.
6. Responsive/accessibility: keyboard navigation, labels, contrast, mobile layouts, clear status/cancel, no misleading trust labels. Playwright web E2E with fixture backend and actual scoped endpoints; mobile test transcript/approval state using test emulator or simulator. Record not run if unavailable. No live push/speech required for fake gate.
7. Provide owner quickstart and demo script, screenshot evidence with synthetic data; test cross-project navigation and authorization backend independent of UI. Record UX limitations and manual acceptance.
## V2 implementation requirements (mandatory)
- Implement UI for inbox suggestion acceptance/dismissal -> scoped editable draft -> separate explicit commit. Display source provenance as untrusted; no automatic tools. Owner question queue above progress with exact question version/digest/choices/deadline, answer/decline through authenticated question endpoint, never action approval. Handle stale/expired/duplicate/early answer and durable restart. Distinct approval UI exact action hash. Show UNCERTAIN/REQUIRES_REVIEW/partial truth.
- Notifier priority P0 questions/approvals, P1 completion/failure, P2 coalesced progress; P0 reserved capacity, bounded fair priority queue and retry/dedup state. Typed in-app, phone push and messaging adapter with verified owner registration; fixed templates/redacted opaque refs, no arbitrary recipients/raw content; notification reply/link/voice cannot authorize. Fake-first, no external messaging unless scoped consent and verified owner channel, no Comms Agent.
- Delivery state PENDING/DISPATCHING/SENT/READ/RETRY_WAIT/FAILED, in-app fallback; use stable ID and provider dedup if supported, UI handles duplicate/no guarantee. Test flood priority, failure/restart, stale recipient, reconnect reload authoritative state after dropped volatile event. Show learning L0 observations only diagnostic after execution; no promotion.
## Expected files
apps/web-console/, apps/mobile-app/, src/buddy/notifier/, integrations/{speech,push,messaging}/, API OpenAPI client, tests/e2e/, notification migrations.
## Test gate
| ID | Test | Expected evidence |
|---|---|---|
| P12-T01 | web login/goal draft/commit/track mock workflow | accurate state, errors/empty/loading, no duplicate submit |
| P12-T02 | scoped artifacts/inbox/learning navigation and XSS-safe rendering | no cross-scope data; hostile text not executed |
| P12-T03 | voice ambiguous request and read-back | clarify/draft only; no automatic goal or approval |
| P12-T04 | exact approval/expiry/revoke/stale hash and double submit | server authority, correct error, no duplicate write |
| P12-T05 | cancel, partial/unknown receipt, reconnect | visible truthful state, no false rollback/completion |
| P12-T06 | notification loss/duplicates/offline | dedup/retry; privacy; no execution by notification |
| P12-T07 | keyboard/mobile usability + E2E | screenshots/test logs; mobile simulator limitation disclosed if blocked |
| P12-T08 | inbox accepted/dismissed to draft, commit explicit in UI | provenance shown as untrusted; no goal until commit; repeated accept/commit one draft/goal |
| P12-T09 | priority owner question UI + authenticated answer across restart/expiry | correct distinct endpoint, one durable resume, stale/foreign rejected; no action approval |
| P12-T10 | progress flood vs P0 question/approval queue | P0 dispatched within configured fake target, progress coalesced; no loss of durable request |
| P12-T11 | fake messaging/phone push fixed owner template; arbitrary recipient/content and reply | denied arbitrary send, minimal payload, answer only in authenticated UI; duplicate safe |
| P12-T12 | delivery states/read acknowledgement/reconnect/dropped hints | accurate server snapshot, idempotent read, in-app failure fallback; no execution authority |
## Owner walkthrough
Use web to submit demo optimization, watch tasks and inspect diff, reject first approval, then run new goal and approve exact actions. Simulate stale approval and verify UI refresh. Read learning observations. Try mobile voice command and edit transcript before commit; no voice approval. Verify push opens review only. Run all prior regression.
## Stop gate
No real external speech/push unless opted in. UI cannot bypass backend controls. If simulator unavailable, mark mobile acceptance pending; don't claim mobile complete. Keep P12 core acceptance blocked until required manual checks done or owner explicitly narrows scope.
## Codex prompt
Implement P12 only: original web console and mobile voice/read-back, exact-action review, scoped status/evidence, durable notifications. Keep server authority and fake adapters default. Run P12-T01–T12 plus prior regression; include screenshots, evidence/P12-GATE.md and explicit untested items. Stop.

Mandatory V2: read docs/architecture/10–14, V2-Test-Checkpoint-Catalog.md and the new gate rows above. Implement and actually run every mandatory test through P12-T12; preserve prior gate IDs. Report per-requirement evidence and stop.
