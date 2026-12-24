import assert from "node:assert/strict";
import { test } from "node:test";
import { load } from "./load.mjs";

const {
  FEED_LIMIT, INBOX_SEARCH_PAGES, appendOlder, canRevoke, canSuggest, findInboxItem, keepsDraftKey,
  mergeLatest, revokeNotice, viewState, workflowSettled,
} = await load("logic");
const { ApiError } = await load("api");
const { errorText } = await load("messages");

test("a draft key survives every open outcome and is replaced only after a definitive answer", () => {
  for (const [status, code] of [
    [0, "NETWORK_UNCERTAIN"], [409, "DRAFT_REQUEST_PENDING"], [503, "DEPENDENCY_UNAVAILABLE"],
    [503, "MODEL_CAPACITY_BUSY"], [500, "INTERNAL_ERROR"], [502, "INVALID_RESPONSE"], [429, "RATE_LIMITED"],
  ]) assert.equal(keepsDraftKey({ status, code }), true, code);
  for (const [status, code] of [
    [503, "MODEL_TIMEOUT"], [503, "MODEL_OUTPUT_INVALID"], [503, "MODEL_PROVIDER_ERROR"], [503, "MODEL_BUDGET_DENIED"],
    [409, "IDEMPOTENCY_CONFLICT"], [422, "INVALID_REQUEST"],
  ]) assert.equal(keepsDraftKey({ status, code }), false, code);
});

test("only loaded data can be reported as empty", () => {
  const items = data => data.items;
  const error = new ApiError(503, "DEPENDENCY_UNAVAILABLE");
  assert.equal(viewState({ loading: true }, items), "loading");
  assert.equal(viewState({ loading: false, error }, items), "unavailable");
  assert.equal(viewState({ loading: false, data: { items: [] } }, items), "empty");
  assert.equal(viewState({ loading: false, error, data: { items: [1] } }, items), "ready");
});

test("goal lists open on a workflow result or refusal, but wait out a rate limit or lost connection", () => {
  assert.equal(workflowSettled({ loading: true }), false);
  assert.equal(workflowSettled({ loading: false, data: { version: 1 } }), true);
  assert.equal(workflowSettled({ loading: false, error: new ApiError(404, "NOT_FOUND") }), true);
  assert.equal(workflowSettled({ loading: false, error: new ApiError(500, "INTERNAL_ERROR") }), true);
  assert.equal(workflowSettled({ loading: false, error: new ApiError(429, "READ_COOLDOWN") }), false);
  assert.equal(workflowSettled({ loading: false, error: new ApiError(0, "NETWORK_UNCERTAIN") }), false);
});

test("inbox search finds an item on any page and says whether it saw the whole inbox", async () => {
  const pages = { first: { items: [{ id: "c" }], next_cursor: "c" }, c: { items: [{ id: "b" }], next_cursor: "b" },
    b: { items: [{ id: "a" }], next_cursor: null } };
  const reads = [];
  const read = async cursor => { reads.push(cursor); return pages[cursor ?? "first"]; };
  assert.deepEqual(await findInboxItem("a", undefined, read), { item: { id: "a" }, exhausted: false });
  assert.deepEqual(reads, [undefined, "c", "b"]);
  reads.length = 0;
  assert.deepEqual((await findInboxItem("b", "c", read)).item, { id: "b" });
  assert.deepEqual(reads, ["c"]);
  assert.deepEqual(await findInboxItem("gone", undefined, read), { exhausted: true });
  reads.length = 0;
  assert.deepEqual(await findInboxItem("gone", null, read), { exhausted: true });
  assert.deepEqual(reads, []);
  let count = 0;
  assert.deepEqual(await findInboxItem("gone", undefined, async () => ({ items: [], next_cursor: "p" + ++count })), { exhausted: false });
  assert.equal(count, INBOX_SEARCH_PAGES);
  count = 0;
  assert.deepEqual(await findInboxItem("gone", undefined, async () => { count++; return { items: [], next_cursor: "same" }; }), { exhausted: false });
  assert.equal(count, 2);
  await assert.rejects(findInboxItem("a", undefined, async () => { throw new ApiError(429, "RATE_LIMITED"); }), { status: 429 });
});

test("a summarized item can be suggested again only once its loaded suggestions are all gone", () => {
  const item = { status: "SUMMARIZED" };
  const loaded = (...statuses) => ({ loading: false, data: { items: statuses.map(status => ({ status })) } });
  assert.equal(canSuggest({ status: "NEW" }, { loading: true }), true);
  assert.equal(canSuggest(item, loaded()), true);
  assert.equal(canSuggest(item, loaded("EXPIRED")), true);
  for (const status of ["SUGGESTED", "ACCEPTED", "DISMISSED"]) assert.equal(canSuggest(item, loaded(status)), false);
  assert.equal(canSuggest(item, { loading: true }), false);
  assert.equal(canSuggest(item, { ...loaded(), error: new ApiError(503, "X") }), false);
  assert.equal(canSuggest({ status: "DISMISSED" }, loaded()), false);
  assert.equal(canSuggest(undefined, loaded()), false);
});

test("revoke is hidden only by a matching receipt that proves success", () => {
  const preview = { state: "APPROVED", action_hash: "a" };
  const receipt = (state, action_hash = "a") => ({ state, action_hash });
  assert.equal(canRevoke(preview, false, undefined), true);
  assert.equal(canRevoke(preview, false, receipt("SUCCEEDED")), false);
  assert.equal(canRevoke(preview, false, receipt("SUCCEEDED", "b")), true);
  for (const state of ["NOT_STARTED", "EXECUTING", "UNKNOWN", "FAILED_DEFINITE"]) assert.equal(canRevoke(preview, false, receipt(state)), true);
  assert.equal(canRevoke(preview, true, undefined), false);
  assert.equal(canRevoke(undefined, false, undefined), false);
  for (const state of ["NEEDS_APPROVAL", "REVOKED", "DENIED"]) assert.equal(canRevoke({ ...preview, state }, false, undefined), false);
});

const notice = (id, extra = {}) => ({ notification_id: String(id), created_at: "t" + id, ...extra });
const feed = (ids, next_cursor) => ({ items: ids.map(id => notice(id)), next_cursor });
const ids = page => page.items.map(item => Number(item.notification_id));

test("a refreshed first page keeps the rows it pushed out, in server order and without repeats", () => {
  let held = appendOlder(mergeLatest(null, feed([5, 4], "4")), "4", feed([3, 2], "2"));
  held = mergeLatest(held, { items: [notice(6), notice(5, { read_at: "now" })], next_cursor: "5" });
  assert.deepEqual(ids(held), [6, 5, 4, 3, 2]);
  assert.equal(held.items[1].read_at, "now");
  assert.equal(held.next_cursor, "2");
});

test("a feed with a possible gap restarts, and a late older page cannot attach to it", () => {
  const held = feed([3, 2], "2");
  assert.deepEqual(mergeLatest(held, feed([9, 8], "8")), feed([9, 8], "8"));
  // Row 3 came back only because its hint was renewed; it does not show the pages still touch.
  const renewed = { items: [notice(9), notice(3, { created_at: "later" })], next_cursor: "3" };
  assert.deepEqual(mergeLatest(held, renewed), renewed);
  assert.deepEqual(appendOlder(feed([9, 8], "8"), "2", feed([1], null)), feed([9, 8], "8"));
  assert.equal(appendOlder(null, "2", feed([1], null)), null);
  assert.deepEqual(mergeLatest(held, feed([], null)), feed([], null));
});

test("the notification feed is bounded and its cursor names the last row kept", () => {
  const start = Array.from({ length: FEED_LIMIT }, (_, index) => FEED_LIMIT - index);
  const held = mergeLatest(feed(start, "1"), feed([FEED_LIMIT + 1, FEED_LIMIT], String(FEED_LIMIT)));
  assert.equal(held.items.length, FEED_LIMIT);
  assert.equal(held.next_cursor, "2");
  assert.equal(ids(held).at(-1), 2);
});

test("a full project explains that waiting alone will not admit the goal", () => {
  assert.match(errorText(new ApiError(429, "GOAL_ADMISSION_FULL")), /must finish or be cancelled.*waiting alone/);
  assert.match(errorText(new ApiError(429, "RATE_LIMITED")), /limiting requests/);
  assert.match(errorText(new ApiError(503, "MODEL_CAPACITY_BUSY")), /nothing was started/);
  assert.match(errorText(new ApiError(503, "MODEL_TIMEOUT")), /new attempt/);
  assert.match(errorText(new ApiError(503, "MODEL_BUDGET_DENIED")), /spending cap was reached.*new attempt/);
  assert.match(errorText(new ApiError(422, "MODEL_INPUT_LIMIT")), /too long/);
});

test("a revoke notice says whether the send had already started", () => {
  assert.equal(revokeNotice("EXECUTING"), "Approval revoked, but the send had already started; check the receipt.");
  assert.match(revokeNotice("SUCCEEDED"), /already finished; check the receipt/);
  assert.match(revokeNotice("UNKNOWN"), /not known yet; check the receipt/);
  assert.equal(revokeNotice("NOT_STARTED"), "Approval revoked before any send started.");
  assert.match(revokeNotice("FAILED"), /no effect, and no new send will start/);
  assert.equal(revokeNotice(undefined), undefined);
});

const NOW = Date.parse("2026-12-24T12:00:00Z");
const ago = (ms) => new Date(NOW - ms).toISOString();
const asked = (id, over = {}) => ({ subject_kind: "owner_question", subject_ref: id, goal_status: "WAITING_OWNER", read_at: null, ...over });

test("relative times and deadlines round down and never hide an unreadable value", async () => {
  const { relativeTime, timeLeft } = await load("logic");
  assert.equal(relativeTime(ago(30_000), NOW), "just now");
  assert.equal(relativeTime(ago(119_000), NOW), "1 minute ago");
  assert.equal(relativeTime(ago(3 * 3_600_000), NOW), "3 hours ago");
  assert.equal(relativeTime(ago(20 * 86_400_000), NOW), "");
  assert.equal(relativeTime("nonsense", NOW), "");
  assert.deepEqual(timeLeft(ago(-3_599_000), NOW), { text: "59 minutes left", urgent: false });
  assert.deepEqual(timeLeft(ago(-30_000), NOW), { text: "Less than a minute left", urgent: true });
  assert.deepEqual(timeLeft(ago(0), NOW), { text: "Time is up", urgent: true });
  assert.deepEqual(timeLeft("nonsense", NOW), { text: "Deadline unavailable", urgent: true });
});

test("a decision leaves the desk only when the server's record settles it", async () => {
  const { openPrompts, promptWaiting } = await load("logic");
  const items = [asked("a", { read_at: ago(1) }), asked("a"), asked("b", { goal_status: "COMPLETED" }),
    asked("c", { subject_kind: "action_approval" }), asked("d", { subject_kind: "workflow_outcome" })];
  assert.deepEqual(openPrompts(items).map((item) => item.subject_ref), ["a", "c"]);
  const item = asked("a"), later = ago(-60_000);
  assert.equal(promptWaiting({ item }, NOW), true, "an unread record proves nothing");
  assert.equal(promptWaiting({ item, question: { state: "OPEN", expires_at: later } }, NOW), true);
  assert.equal(promptWaiting({ item, question: { state: "ANSWERED", expires_at: later } }, NOW), false);
  assert.equal(promptWaiting({ item, question: { state: "OPEN", expires_at: ago(1) } }, NOW), false);
  assert.equal(promptWaiting({ item, action: { state: "NEEDS_APPROVAL", expires_at: later } }, NOW), true);
  assert.equal(promptWaiting({ item, action: { state: "APPROVED", expires_at: later } }, NOW), false);
});

test("decision checks stay inside one minute's allowance and reach every decision", async () => {
  const { PROMPT_CHECKS, promptsToCheck } = await load("logic");
  const prompts = Array.from({ length: 15 }, (_, index) => asked("p" + index));
  const at = new Map();
  let reads = [], perMinute = [];
  for (let now = 0; now < 240_000; now += 10_000) {
    const due = promptsToCheck(prompts, (id) => at.get(id), reads, now);
    for (const item of due) { at.set(item.subject_ref, now); reads.push(now); }
    perMinute.push(reads.filter((time) => now - time < 60_000).length);
  }
  assert.ok(Math.max(...perMinute) <= PROMPT_CHECKS, String(perMinute));
  assert.equal(at.size, prompts.length);
});

test("progress counts finished steps of the same plan only", async () => {
  const { planProgress } = await load("logic");
  const plan = { plan_revision: 2, items: [{ task_id: "a" }, { task_id: "b" }] };
  const timeline = { plan_revision: 2, items: [{ task_id: "a", status: "COMPLETED" }, { task_id: "b", status: "RUNNING" }, { task_id: "old", status: "COMPLETED" }] };
  assert.deepEqual(planProgress(plan, timeline), { done: 1, total: 2 });
  assert.equal(planProgress(plan, { ...timeline, plan_revision: 1 }), undefined);
  assert.equal(planProgress(undefined, timeline), undefined);
});

test("unsettled goals are never grouped as finished and every state has a plain summary", async () => {
  const { goalGroup, goalSummary } = await load("logic");
  for (const state of ["UNCERTAIN", "REQUIRES_REVIEW", "PARTIAL"]) assert.equal(goalGroup(state), "check");
  for (const state of ["COMPLETED", "FAILED", "CANCELLED"]) assert.equal(goalGroup(state), "done");
  for (const state of ["COMMITTED", "PLANNING", "RUNNING", "WAITING_OWNER", "VERIFYING", "CANCEL_REQUESTED"]) {
    assert.equal(goalGroup(state), "active");
    assert.notEqual(goalSummary(state), goalSummary("NOT_A_STATE"));
  }
});

test("the tests_pass criterion always stands alone", async () => {
  const { toggleCriterion } = await load("logic");
  assert.equal(toggleCriterion("manifest_present", "artifact_hash_verified"), "manifest_present\nartifact_hash_verified");
  assert.equal(toggleCriterion("manifest_present\nartifact_hash_verified", "tests_pass"), "tests_pass");
  assert.equal(toggleCriterion("tests_pass", "manifest_present"), "manifest_present");
  assert.equal(toggleCriterion("manifest_present", "manifest_present"), "");
});
