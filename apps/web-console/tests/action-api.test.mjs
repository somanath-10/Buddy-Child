import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// Match Vite's TypeScript transpilation without starting a server or writing a build.
const source = await readFile(new URL("../src/api.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
});
const { OwnerApi } = await import("data:text/javascript;base64," + Buffer.from(outputText + "\n//# sourceURL=web-console/src/api.ts").toString("base64"));

const actionId = "00000000-0000-0000-0000-000000000001";
const project = "00000000-0000-0000-0000-000000000002";
const owner = "00000000-0000-0000-0000-000000000003";
const goal = "00000000-0000-0000-0000-000000000004";
const approvalId = "00000000-0000-0000-0000-000000000005";
const otherId = "00000000-0000-0000-0000-000000000008";
const expires = "2035-01-01T00:00:00.654321Z";
const branch = "buddy/" + "a".repeat(32) + "/r1";
const git = { installation_id: "installation", repository_id: "demo_repo", base_sha: "b".repeat(40) };
const payloads = [
  { operation: "fake_publish", target_id: "fixture_target", artifact_sha256: "a".repeat(64) },
  { operation: "github.publish_branch", ...git, commit_sha: "c".repeat(40), branch, artifact_sha256: "a".repeat(64) },
  { operation: "github.create_pull_request", ...git, head_branch: branch, head_sha: "c".repeat(40), base_branch: "main", title: "Fixture: review", body: "" },
];

function fixture(payload = payloads[0], overrides = {}) {
  const action = {
    schema_version: 2, action_id: actionId, goal_id: goal, task_id: "publish", project_id: project,
    actor_scope_id: owner, plan_revision: 1, payload, ...overrides,
  };
  // The wire shape uses only fixed ASCII property names and scalar values.
  const keyOrder = [...new Set([...Object.keys(action), ...Object.keys(payload)])].sort();
  const action_hash = createHash("sha256").update(JSON.stringify(action, keyOrder)).digest("hex");
  return { action, action_hash, state: "NEEDS_APPROVAL", version: 2, policy_version: 1,
    expires_at: expires, outcome: "NEEDS_APPROVAL", reason: "fixture_only" };
}

function mockFetch(t, response, inspect = () => {}) {
  const mock = async (url, options) => {
    inspect(url, options);
    return typeof response === "function" ? response() : Response.json(response);
  };
  t.mock.method(globalThis, "fetch", mock);
  return new OwnerApi("fixture.owner.token");
}

test("all three operation previews round-trip, including their canonical action hashes", async t => {
  let response;
  const api = mockFetch(t, () => Response.json(response));
  for (const payload of payloads) {
    response = fixture(payload);
    assert.deepEqual(await api.action(project, actionId), response);
  }
});

test("foreign, incomplete, malformed and hash-mismatched action previews do not reach the renderer", async t => {
  let response;
  const api = mockFetch(t, () => response === undefined ? new Response(null, { status: 204 }) : Response.json(response));
  const good = fixture();
  for (const bad of [
    undefined, null, [], {},
    fixture(payloads[0], { action_id: otherId }), fixture(payloads[0], { project_id: otherId }),
    fixture(payloads[0], { actor_scope_id: "missing_scope" }), fixture(payloads[0], { plan_revision: 4 }),
    fixture({ operation: "fake_publish", artifact_sha256: "a".repeat(64) }),
    fixture({ ...payloads[0], target_id: { untrusted: "object" } }),
    fixture({ ...payloads[1], branch: "not-an-approved-branch" }),
    fixture({ ...payloads[2], operation: "unsupported" }),
    fixture({ ...payloads[2], extra: "not an action field" }),
    { ...good, action: { ...good.action, payload: { ...good.action.payload, target_id: "different" } } },
    { ...good, version: "2" }, { ...good, policy_version: 1.1 },
    { ...good, state: "UNRECOGNIZED" }, { ...good, reason: {} },
    { ...good, expires_at: "2035-02-31T00:00:00Z" }, { ...good, expires_at: "2035-01-01T00:00:00" },
  ]) {
    response = bad;
    await assert.rejects(() => api.action(project, actionId), { status: 502, code: "ACTION_PREVIEW_UNVERIFIED" });
  }
});

test("decision acknowledgements retain only the exact event, action, result and next version", async t => {
  let response;
  const sent = [];
  const api = mockFetch(t, () => response === undefined ? new Response(null, { status: 204 }) : Response.json(response, { status: 202 }),
    (url, options) => sent.push({ url, ...options, body: JSON.parse(options.body) }));
  const preview = fixture();
  const accepted = { approval_id: approvalId, action_id: actionId, state: "APPROVED", version: 3 };
  for (const bad of [
    undefined, null, [], {}, { ...accepted, action_id: otherId }, { ...accepted, approval_id: otherId },
    { ...accepted, state: "DENIED" }, { ...accepted, version: 2 }, { ...accepted, version: "3" },
  ]) {
    response = bad;
    await assert.rejects(() => api.decideAction(project, preview, "approve", "fixture-key", approvalId),
      { status: 502, code: "ACTION_DECISION_UNCONFIRMED" });
  }
  for (const [decision, state, endpoint] of [
    ["approve", "APPROVED", "approval"], ["decline", "DENIED", "approval"], ["revoke", "REVOKED", "revoke"],
  ]) {
    response = decision === "revoke" ? { ...accepted, state, effect_state: "EXECUTING" } : { ...accepted, state };
    assert.deepEqual(await api.decideAction(project, decision === "revoke" ? { ...preview, state: "APPROVED" } : preview, decision, "fixture-key", approvalId), response);
    const request = sent.at(-1);
    assert.equal(request.url, `/api/v1/actions/${actionId}/${endpoint}?project_id=${project}`);
    assert.equal(request.headers["Idempotency-Key"], "fixture-key");
    assert.deepEqual(request.body, {
      schema_version: 2, approval_id: approvalId, action_id: actionId, action_hash: preview.action_hash,
      project_id: project, actor_scope_id: owner, policy_version: 1, expected_version: 2, expires_at: expires, decision,
    });
  }
  // Only a revoke reply carries the send state, and only from the closed set.
  const revoked = { ...accepted, state: "REVOKED" };
  for (const [decision, bad] of [
    ["revoke", revoked], ["revoke", { ...revoked, effect_state: "STOPPED" }], ["revoke", { ...revoked, effect_state: null }],
    ["approve", { ...accepted, effect_state: "NOT_STARTED" }],
  ]) {
    response = bad;
    await assert.rejects(() => api.decideAction(project, decision === "revoke" ? { ...preview, state: "APPROVED" } : preview, decision, "fixture-key", approvalId),
      { status: 502, code: "ACTION_DECISION_UNCONFIRMED" });
  }
  const sentBefore = sent.length;
  const malformed = { ...preview, action: { ...preview.action, payload: { ...preview.action.payload, target_id: "different" } } };
  await assert.rejects(() => api.decideAction(project, malformed, "approve", "fixture-key", approvalId),
    { status: 409, code: "ACTION_SCOPE_CHANGED" });
  assert.equal(sent.length, sentBefore);
});

test("execution receipt rejects wrong ID, false success, malformed metadata and unknown state", async t => {
  let response;
  const api = mockFetch(t, () => Response.json(response));
  const started = { action_id: actionId, action_hash: fixture().action_hash, state: "NOT_STARTED",
    receipt_digest: null, attempt_no: null, updated_at: null };
  const succeeded = { ...started, state: "SUCCEEDED", receipt_digest: "c".repeat(64), attempt_no: 1, updated_at: expires };
  for (const bad of [
    null, {}, { ...started, action_id: otherId }, { ...started, action_hash: "invalid" },
    { ...started, state: "SUCCEEDED" }, { ...succeeded, receipt_digest: null }, { ...succeeded, state: "UNKNOWN" },
    { ...started, updated_at: expires }, { ...succeeded, attempt_no: 4 }, { ...succeeded, updated_at: 42 },
    { ...started, state: "UNRECOGNIZED" },
  ]) {
    response = bad;
    await assert.rejects(() => api.actionReceipt(project, actionId),
      { status: 502, code: "ACTION_RECEIPT_UNVERIFIED" });
  }
  for (const ok of [started, succeeded, { ...succeeded, state: "RECONCILING", receipt_digest: null }]) {
    response = ok;
    assert.deepEqual(await api.actionReceipt(project, actionId), ok);
  }
});

test("a scoped read 429 pauses other reads without retrying mutations", async t => {
  let now = 100;
  const performanceDescriptor = Object.getOwnPropertyDescriptor(globalThis, "performance");
  Object.defineProperty(globalThis, "performance", { configurable: true, value: { now: () => now } });
  t.after(() => Object.defineProperty(globalThis, "performance", performanceDescriptor));
  const calls = [];
  const api = mockFetch(t, () => calls.length === 1
    ? Response.json({ code: "RATE_LIMITED" }, { status: 429, headers: { "Retry-After": "60" } })
    : Response.json({ actor_id: owner }), (path, request) => calls.push([path, request.method]));
  await assert.rejects(() => api.me(), { status: 429 });
  now += 59_999;
  await assert.rejects(() => api.projects(), { status: 429, code: "READ_COOLDOWN" });
  assert.equal(calls.length, 1);
  await api.createDraft(project, "review a fixture", approvalId);
  assert.equal(calls.length, 2);
  assert.equal(calls[1][1], "POST");
  now++;
  assert.equal((await api.me()).actor_id, owner);
  assert.equal(calls.length, 3);
});

test("a confirmed decision re-reads the exact action during a cool-down that still holds background reads", async t => {
  const calls = [];
  const api = mockFetch(t, () => calls.length === 1
    ? Response.json({ code: "RATE_LIMITED" }, { status: 429, headers: { "Retry-After": "60" } })
    : Response.json(fixture()), path => calls.push(path));
  await assert.rejects(() => api.projects(), error => error.status === 429 && error.retryAfterMs > 59_000 && error.retryAfterMs <= 60_000);
  await assert.rejects(() => api.action(project, actionId), error => error.code === "READ_COOLDOWN" && error.retryAfterMs > 0);
  assert.equal(calls.length, 1);
  assert.deepEqual(await api.action(project, actionId, undefined, true), fixture());
  assert.equal(calls.length, 2);
});

test("goal pages keep the server's newest-first order", async t => {
  const items = [otherId, approvalId, goal].map(id => ({ id }));
  const api = mockFetch(t, { items, next_cursor: goal });
  assert.deepEqual((await api.goals(project)).items, items);
});

const question = {
  schema_version: 2, question_id: otherId, project_id: project, goal_id: goal, task_id: "verify",
  plan_revision: 1, kind: "choice", question_text_ref: "confirm_fixture_scope", choice_ids: ["yes", "no"],
  expires_at: expires, state: "OPEN", version: 1, decision_digest: "a".repeat(64),
};

test("question detail and bounded lists reject invalid or foreign previews before displaying them", async t => {
  let value = question;
  const api = mockFetch(t, () => Response.json(value));
  assert.deepEqual(await api.question(project, otherId), question);
  for (const bad of [null, { ...question, question_id: actionId }, { ...question, project_id: owner },
    { ...question, goal_id: "bad" }, { ...question, version: "1" }, { ...question, extra: 1 },
    { ...question, choice_ids: ["yes", "yes"] }, { ...question, kind: "clarification" },
    { ...question, decision_digest: 1 }, { ...question, expires_at: "2035-02-31T00:00:00Z" }]) {
    value = bad;
    await assert.rejects(api.question(project, otherId), { code: "QUESTION_PREVIEW_UNVERIFIED" });
  }
  value = { items: [question] };
  assert.deepEqual(await api.questions(project, goal), value);
  for (const bad of [{ items: [{ ...question, goal_id: owner }] }, { items: [question, question] },
    { items: [question], next_cursor: null }, { items: Array(4).fill(question) }]) {
    value = bad;
    await assert.rejects(api.questions(project, goal), { code: "QUESTION_PREVIEW_UNVERIFIED" });
  }
});

test("a web answer sends only the exact current question and requires its real 202 receipt", async t => {
  const sent = [];
  const accepted = { question_id: otherId, answer_id: approvalId, state: "ANSWERED" };
  let outcome = accepted, status = 202, current = question, draftGoal = { id: goal, project_id: project, draft_id: actionId };
  t.mock.method(globalThis, "fetch", async (url, options) => {
    sent.push([url, options]);
    if (url.includes("/goals/")) return Response.json(draftGoal);
    if (options.method === "GET") return Response.json(current);
    return Response.json(outcome, { status });
  });
  const api = new OwnerApi("fixture.owner.token");
  const answer = (q = question, reply = { kind: "choice", choice: "yes" }) => api.answer(project, otherId, q, reply, "owner-event");
  assert.deepEqual(await answer(), accepted);
  assert.deepEqual(sent.map(([url, { method }]) => [url, method]), [
    [`/api/v1/questions/${otherId}?project_id=${project}`, "GET"],
    [`/api/v1/questions/${otherId}/answer?project_id=${project}`, "POST"],
  ]);
  assert.equal(sent[1][1].headers["Idempotency-Key"], "owner-event");
  assert.deepEqual(JSON.parse(sent[1][1].body), {
    schema_version: 2, expected_version: 1, decision_digest: question.decision_digest, response_kind: "choice", choice_id: "yes",
  });
  for (const changed of [{ version: 2 }, { task_id: "changed" }, { plan_revision: 2 },
    { choice_ids: ["no", "yes"] }, { question_text_ref: "other" }, { decision_digest: "b".repeat(64) },
    { state: "ANSWERED" }, { expires_at: "2036-01-01T00:00:00Z" }]) {
    current = { ...question, ...changed };
    sent.length = 0;
    await assert.rejects(answer(), { status: 409, code: "QUESTION_SCOPE_CHANGED" });
    assert.deepEqual(sent.map(([, request]) => request.method), ["GET"]);
  }
  current = question;
  sent.length = 0;
  await assert.rejects(answer(question, { kind: "choice", choice: "not_offered" }), { status: 409 });
  assert.deepEqual(sent.map(([, request]) => request.method), ["GET"]);
  for (const bad of [null, { ...accepted, question_id: actionId }, { ...accepted, answer_id: "missing" },
    { ...accepted, state: "DECLINED" }, { ...accepted, state: "UNKNOWN" }, { ...accepted, version: 2 }]) {
    outcome = bad;
    await assert.rejects(answer(), { status: 502, code: "QUESTION_ANSWER_UNCONFIRMED" });
  }
  outcome = accepted;
  status = 200;
  await assert.rejects(answer(), { status: 502, code: "QUESTION_ANSWER_UNCONFIRMED" });
  status = 202;
  outcome = { ...accepted, state: "DECLINED" };
  assert.equal((await answer(question, { kind: "decline" })).state, "DECLINED");

  const clarify = { ...question, kind: "clarification", choice_ids: [] };
  current = clarify;
  outcome = accepted;
  assert.deepEqual(await answer(clarify, { kind: "reaffirm" }), accepted);
  assert.equal(JSON.parse(sent.at(-1)[1].body).answer_ref, "draft:" + actionId);
  draftGoal = { ...draftGoal, project_id: owner };
  sent.length = 0;
  await assert.rejects(answer(clarify, { kind: "reaffirm" }), { status: 409 });
  assert.deepEqual(sent.map(([, request]) => request.method), ["GET", "GET"]);
});

test("web ends a current session once for definite identity loss, never on ordinary scope or transient errors", async t => {
  let response, sent = 0;
  t.mock.method(globalThis, "fetch", async () => { sent++; return response(); });
  for (const definitive of [
    () => new Response(null, { status: 401 }),
    () => Response.json({ code: "IDENTITY_DENIED" }, { status: 403 }),
  ]) {
    const expired = [];
    const api = new OwnerApi("fixture.owner.token", session => expired.push(session));
    for (const ordinary of [
      () => Response.json({ code: "SCOPE_DENIED" }, { status: 403 }),
      () => Response.json({ code: "ORIGIN_DENIED" }, { status: 403 }),
      () => new Response('{"code":"IDENTITY_DENIED"}', { status: 403, headers: { "Content-Type": "text/plain" } }),
      () => Response.json({ code: "IDENTITY_DENIED" }, { status: 503 }),
      () => Response.json({ code: "MISSING" }, { status: 404 }),
    ]) {
      response = ordinary;
      await assert.rejects(api.me());
    }
    response = () => { throw new Error("offline"); };
    await assert.rejects(api.me(), { code: "NETWORK_UNCERTAIN" });
    assert.deepEqual(expired, []);
    response = definitive;
    await assert.rejects(api.me(), { code: "IDENTITY_DENIED" });
    assert.deepEqual(expired, [api]);
    const before = sent;
    await assert.rejects(api.projects(), { code: "OWNER_SESSION_ENDED" });
    assert.equal(sent, before);
    assert.equal(expired.length, 1);
  }
});

test("web preflight options are scoped advisory reads and distinguish actionable drafts", async t => {
  const calls = [];
  let value = { project_id: project, intent: "review_repository", targets: ["demo_repo"], criteria: ["manifest_present", "tests_pass"] };
  const api = mockFetch(t, () => Response.json(value), (url, init) => calls.push([url, init.method]));
  const { goalCommitIssue } = await import("data:text/javascript;base64," + Buffer.from(outputText + "\n//# sourceURL=web-console/src/api.ts").toString("base64"));
  const options = await api.goalCommitOptions(project);
  const supported = { intent: "review_repository", target: "Demo_REPO", criteria: ["manifest_present"] };
  assert.deepEqual(calls, [[`/api/v1/goal-commit-options?project_id=${project}`, "GET"]]);
  assert.equal(goalCommitIssue(options, supported), null);
  assert.equal(goalCommitIssue(options, { ...supported, criteria: ["tests_pass"] }), null);
  for (const fields of [
    { intent: "explain" }, { target: null }, { target: "elsewhere" }, { criteria: [] },
    { criteria: ["unknown"] }, { criteria: ["tests_pass", "manifest_present"] },
  ]) assert.equal(typeof goalCommitIssue(options, { ...supported, ...fields }), "string");
  for (const bad of [
    { ...options, project_id: otherId }, { ...options, criteria: [42] }, { ...options, targets: ["bad/target"] },
    { ...options, intent: "explain" }, { ...options, extra: true },
  ]) {
    value = bad;
    await assert.rejects(api.goalCommitOptions(project), { status: 502, code: "INVALID_RESPONSE" });
  }
});

test("a target release binds the exact attempt and accepts only a matching confirmation", async t => {
  let response;
  const sent = [];
  const api = mockFetch(t, () => Response.json(response), (url, options) => sent.push({ url, ...options }));
  const preview = fixture();
  const shown = { action_id: actionId, action_hash: preview.action_hash, state: "AVAILABLE", attempt_no: 1,
    available_at: expires, expires_at: null };
  response = shown;
  assert.deepEqual(await api.targetRelease(project, actionId), shown);
  for (const bad of [null, {}, { ...shown, action_id: otherId }, { ...shown, state: "SUCCEEDED" },
    { ...shown, attempt_no: null }, { ...shown, available_at: 4 }, { ...shown, extra: 1 }]) {
    response = bad;
    await assert.rejects(() => api.targetRelease(project, actionId), { status: 502, code: "TARGET_RELEASE_UNCONFIRMED" });
  }
  const done = { ...shown, state: "AUTHORIZED", expires_at: expires };
  for (const bad of [shown, { ...done, attempt_no: 2 }, { ...done, action_hash: "d".repeat(64) }, null]) {
    response = bad;
    await assert.rejects(() => api.releaseTarget(project, preview, shown, "fixture-key", approvalId),
      { status: 502, code: "TARGET_RELEASE_UNCONFIRMED" });
  }
  response = done;
  assert.deepEqual(await api.releaseTarget(project, preview, shown, "fixture-key", approvalId), done);
  const request = sent.at(-1);
  assert.equal(request.url, `/api/v1/actions/${actionId}/release?project_id=${project}`);
  assert.deepEqual(JSON.parse(request.body), { schema_version: 2, release_id: approvalId, action_id: actionId,
    action_hash: preview.action_hash, project_id: project, actor_scope_id: owner, attempt_no: 1,
    confirmation: "checked_target_manually" });
  const before = sent.length;
  for (const stale of [done, { ...shown, state: "WAITING" }, { ...shown, action_hash: "d".repeat(64) }]) {
    await assert.rejects(() => api.releaseTarget(project, preview, stale, "fixture-key", approvalId),
      { status: 409, code: "ACTION_SCOPE_CHANGED" });
  }
  assert.equal(sent.length, before);
});
