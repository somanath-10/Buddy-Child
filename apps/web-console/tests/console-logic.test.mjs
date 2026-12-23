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
