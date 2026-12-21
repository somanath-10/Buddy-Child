/* Fresh Chromium against the real scoped loopback API. No fabricated responses. */
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";

const require = createRequire(new URL("../../apps/web-console/package.json", import.meta.url));
const { chromium } = require("playwright-core");
const cfg = JSON.parse(readFileSync(0, "utf8"));
const address = new URL(cfg.origin);
assert.equal(address.hostname, "127.0.0.1");
assert.equal(address.protocol, "http:");

const browser = await chromium.launch({
  executablePath: cfg.target || undefined,
  headless: true,
  args: ["--disable-background-networking", "--disable-sync"],
});
const outside = [];
const pageErrors = [];
const decisionPosts = [];
const route = (pg, hash) => pg.goto(cfg.origin + "/#" + hash, { waitUntil: "commit" });
const button = (pg, name) => pg.getByRole("button", { name, exact: true });
const workspace = (pg) => pg.getByRole("navigation", { name: "Workspace" });
async function page(width = 1150) {
  const ctx = await browser.newContext({ viewport: { width, height: 850 } });
  await ctx.route("**/*", (request) => {
    const dest = new URL(request.request().url());
    if (dest.origin === cfg.origin || dest.protocol === "data:" || dest.protocol === "blob:") return request.continue();
    outside.push(dest.origin);
    return request.abort("blockedbyclient");
  });
  const pg = await ctx.newPage();
  pg.setDefaultTimeout(8500);
  pg.on("pageerror", (error) => pageErrors.push(error.message));
  pg.on("request", (req) => {
    const path = new URL(req.url()).pathname;
    if (req.method() === "POST" && (/^\/api\/v1\/goals$/.test(path) || /\/(?:approval|revoke|answer)$/.test(path))) decisionPosts.push(path);
  });
  return pg;
}
async function signIn(pg, token) {
  await pg.getByLabel(/Owner (access )?token/).fill(token);
  await button(pg, "Sign in").click();
  await workspace(pg).waitFor();
}
async function fillReview(pg, criteria) {
  await pg.getByLabel("Intent", { exact: true }).selectOption("review_repository");
  await pg.getByLabel("Repository target", { exact: true }).fill("demo");
  await pg.getByLabel("Acceptance criteria (one per line)", { exact: true }).fill(criteria);
}
async function api(path, token = cfg.token, project = cfg.project) {
  const url = new URL("/api/v1" + path, cfg.origin);
  url.searchParams.set("project_id", project);
  const r = await fetch(url, { headers: { Authorization: "Bearer " + token, Origin: cfg.origin }, redirect: "error" });
  return [r.status, await r.json()];
}

try {
  const local = await page(390);
  await route(local, "draft");
  await signIn(local, cfg.token);
  await local.getByLabel("Owner request", { exact: true }).fill("Fix it");
  let originalDraft;
  let draftKey;
  let sends = 0;
  const draftRoute = "**/api/v1/intent-drafts";
  const observeDraft = async (intercept) => {
    sends++;
    const key = await intercept.request().headerValue("idempotency-key");
    if (sends === 1) {
      draftKey = key;
      const first = await intercept.fetch();
      assert.equal(first.status(), 201);
      originalDraft = (await first.json()).id;
      await intercept.abort("failed");
    } else {
      assert.equal(key, draftKey);
      await intercept.continue();
    }
  };
  await local.route(draftRoute, observeDraft);
  await button(local, "Create draft").click();
  await local.getByRole("alert").getByText(/No response was confirmed/).waitFor();
  assert.ok(draftKey);
  assert.equal(sends, 1, "a lost draft response must not auto-retry");
  await button(local, "Create draft").click();
  await local.waitForURL(/#draft\/[0-9a-f-]+$/);
  const id = new URL(local.url()).hash.split("/").at(-1);
  assert.equal(sends, 2);
  assert.equal(id, originalDraft);
  await local.unroute(draftRoute, observeDraft);
  const review = local.getByTestId("draft-review");
  await review.locator('[data-state="CLARIFY"]').waitFor();
  await local.getByText("Clarification needed", { exact: true }).waitFor();
  assert(await button(local, "Commit goal").isDisabled());
  assert.deepEqual((await api("/intent-drafts/" + id))[1].status, "CLARIFY");

  const peer = await page();
  await route(peer, "draft/" + id);
  await signIn(peer, cfg.token);
  await fillReview(peer, "manifest_present");
  const saved = peer.waitForResponse((r) => r.request().method() === "PATCH" && new URL(r.url()).pathname.endsWith("/" + id));
  await button(peer, "Save draft").click();
  assert.equal((await saved).status(), 200);
  await peer.getByTestId("draft-review").locator('[data-state="DRAFT"]').waitFor();

  await fillReview(local, "artifact_hash_verified");
  const stale = local.waitForResponse((r) => r.request().method() === "PATCH" && new URL(r.url()).pathname.endsWith("/" + id));
  await button(local, "Save draft").click();
  assert.equal((await stale).status(), 409);
  await local.getByRole("alert").getByText(/record changed or the request conflicts/i).waitFor();
  assert.deepEqual((await api("/intent-drafts/" + id))[1].criteria, ["manifest_present"]);
  await button(local, "Refresh from server").click();
  await review.locator('[data-state="DRAFT"]').waitFor();
  assert.equal(await local.getByLabel("Acceptance criteria (one per line)", { exact: true }).inputValue(), "manifest_present");
  for (const width of [390, 320]) {
    await local.setViewportSize({ width, height: 850 });
    assert(await local.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "real draft stays within the phone viewport");
  }

  // Opening a fresh document at the same protected deep link must not restore a bearer.
  assert(!await local.evaluate((t) => [localStorage, sessionStorage].some(s => JSON.stringify(s).includes(t)), cfg.token));
  assert(!(await local.context().cookies()).some((cookie) => cookie.value.includes(cfg.token)));
  await local.reload();
  await local.getByLabel(/Owner (access )?token/).waitFor();
  assert.equal(await workspace(local).count(), 0);
  await signIn(local, cfg.other);
  await route(local, "draft/" + id);
  await local.getByText(/unavailable in the selected project/i).waitFor();
  assert.equal(await local.getByLabel("Acceptance criteria (one per line)", { exact: true }).count(), 0);
  assert.equal((await api("/intent-drafts/" + id, cfg.other, cfg.project))[0], 404);
  await button(local, "Sign out").click();
  await local.getByLabel(/Owner (access )?token/).waitFor();
  assert.equal(await workspace(local).count(), 0);

  // Read a real P0 while still OPEN. Reading never completes the request.
  await route(peer, "notifications");
  const forQuestion = (id) => peer.locator("li.notification-record")
    .filter({ has: peer.locator('a[href="#question/' + id + '"]') });
  const notice = forQuestion(cfg.question);
  await notice.getByRole("button", { name: "Mark as read", exact: true }).press("Enter");
  const acknowledgement = notice.getByText("Read in app", { exact: true });
  await acknowledgement.waitFor();
  assert(await acknowledgement.evaluate((node) => document.activeElement === node), "acknowledgement retains keyboard focus");

  // If the user moved focus during the request, the same update must not steal it.
  const moved = forQuestion(cfg.questionMove);
  let entered, release;
  const inflight = new Promise((resolve) => { entered = resolve; });
  const waitBeforeGateway = new Promise((resolve) => { release = resolve; });
  await peer.route("**/api/v1/notifications/" + cfg.noticeMove + "/read?*", async (request) => {
    entered();
    await waitBeforeGateway;
    return request.continue();
  });
  await moved.getByRole("button", { name: "Mark as read", exact: true }).press("Enter");
  await inflight;
  const link = moved.getByRole("link", { name: "Review question", exact: true });
  try {
    await link.focus();
  } finally {
    release();
  }
  await moved.getByText("Read in app", { exact: true }).waitFor();
  assert(await link.evaluate((node) => document.activeElement === node), "acknowledgement did not override moved focus");
  assert.equal((await api("/questions/" + cfg.question))[1].state, "OPEN");
  assert((await api("/notifications"))[1].items.some((item) => item.notification_id === cfg.notice && item.read_at));
  await route(peer, "desk");
  const lane = peer.locator("section").filter({ has: peer.getByRole("heading", { name: "Questions", exact: true }) });
  await lane.getByRole("button", { name: "Open review", exact: true }).nth(1).waitFor();
  const rows = lane.locator("li");
  const matched = await rows.count();
  assert(matched === 2, "both acknowledged open prompts remain discoverable");
  const discovered = new Set();
  for (let index = 0; index < matched; index += 1) {
    await rows.nth(index).getByRole("button", { name: "Open review", exact: true }).click();
    await peer.getByTestId("question-review").locator('[data-state="OPEN"]').waitFor();
    discovered.add(new URL(peer.url()).hash.split("/").at(-1));
    if (index + 1 < matched) {
      await route(peer, "desk");
      await lane.locator("li").first().waitFor();
    }
  }
  assert.deepEqual(discovered, new Set([cfg.question, cfg.questionMove]));
  await peer.getByTestId("question-review").locator('[data-state="OPEN"]').waitFor();
  assert.equal(await button(peer, "Approve exact action").count(), 0);

  // Goal finder: paging and local filtering use real scoped rows. An exact ID can
  // jump past the current page, but is still not an authorization credential.
  await route(peer, "goals");
  const search = peer.getByLabel("Target, status, or goal ID", { exact: true });
  await peer.getByText("Page 1 · 20 of 20 shown", { exact: true }).waitFor();
  await search.fill("dEmO");
  await peer.getByText("Page 1 · 20 of 20 shown", { exact: true }).waitFor();
  const awaitingOwnerOnPage = await peer.locator('[data-state="WAITING_OWNER"]').count();
  assert(awaitingOwnerOnPage >= 1 && awaitingOwnerOnPage <= 2);
  await search.fill("waiting for owner");
  await peer.getByText("Page 1 · " + awaitingOwnerOnPage + " of 20 shown", { exact: true }).waitFor();
  await search.fill("no matching target");
  assert.equal(new URL(peer.url()).hash, "#goals");
  await peer.getByText("No matches on this page. Try another page or a full goal ID.", { exact: true }).waitFor();
  assert(await button(peer, "Open exact ID").isDisabled());
  await search.fill(cfg.goalPageTwo.slice(0, -1));
  await peer.getByText("Page 1 · 0 of 20 shown", { exact: true }).waitFor();
  await button(peer, "Next page").click();
  await peer.getByText("Page 2 · 1 of 1 shown", { exact: true }).waitFor();
  await button(peer, "Previous page").click();
  await peer.getByText("Page 1 · 0 of 20 shown", { exact: true }).waitFor();

  await peer.setViewportSize({ width: 320, height: 850 });
  await search.fill("  " + cfg.goalPageTwo.toUpperCase() + "  ");
  assert(await peer.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "goal finder fits the phone viewport");
  await search.press("Enter");
  await peer.locator(".goal-identifier").getByText(cfg.goalPageTwo, { exact: true }).waitFor();

  await route(peer, "goals");
  await search.fill(cfg.foreignGoal);
  const foreignReads = [];
  peer.on("request", req => {
    const path = new URL(req.url()).pathname;
    if (path.startsWith("/api/v1/goals/" + cfg.foreignGoal)) foreignReads.push(path);
  });
  await button(peer, "Open exact ID").click();
  await peer.getByText(/unavailable in the selected project/i).first().waitFor();
  assert.equal(await peer.locator(".goal-identifier").count(), 0);
  assert.deepEqual(foreignReads, ["/api/v1/goals/" + cfg.foreignGoal]);

  // Pause at the browser boundary to observe cancellation, without relying on
  // sign-out to reverse anything that the server might already have processed.
  const held = req => {
    const url = new URL(req.url());
    if (url.pathname === "/api/v1/projects" && url.searchParams.has("cursor")) return "projects";
    if (url.pathname === "/api/v1/intent-drafts" && req.method() === "POST") return "draft";
    return null;
  };
  let releaseRequests, sawBoth;
  const pause = new Promise(resolve => { releaseRequests = resolve; });
  const pendingAtBrowser = new Promise(resolve => { sawBoth = resolve; });
  const paused = new Set();
  const hold = async intercepted => {
    const key = held(intercepted.request());
    if (!key) return intercepted.continue();
    paused.add(key);
    if (paused.size === 2) sawBoth();
    await pause;
    await intercepted.abort().catch(() => {}); // Requests canceled by the browser are already finished.
  };
  await peer.route("**/api/v1/projects?*", hold);
  await peer.route("**/api/v1/intent-drafts", hold);
  try {
    await route(peer, "draft");
    await button(peer, "More projects").click();
    await peer.getByLabel("Owner request", { exact: true }).fill("Review my demo repo, do not deploy.");
    await button(peer, "Create draft").click();
    await pendingAtBrowser;
    const projectsAborted = peer.waitForEvent("requestfailed", req => held(req) === "projects");
    const draftAborted = peer.waitForEvent("requestfailed", req => held(req) === "draft");
    await button(peer, "Sign out").click();
    await Promise.all([projectsAborted, draftAborted]);
    await signIn(peer, cfg.other);
    const newProject = peer.getByLabel("Project", { exact: true });
    assert.deepEqual(await newProject.locator("option").allTextContents(), ["Fixture project B"]);
    assert.equal(await button(peer, "More projects").count(), 0);
  } finally {
    releaseRequests();
  }
  assert.deepEqual(decisionPosts, []);
  assert.deepEqual(outside, []);
  assert.deepEqual(pageErrors, []);
  process.stdout.write(JSON.stringify({
    direct_ambiguous_draft_awaited_clarification: true,
    competing_browser_edit_rejected_stale_version: true,
    protected_draft_within_viewports: [390, 320],
    bearer_absent_after_reload_and_other_owner_denied: true,
    read_open_notification_left_question_discoverable_and_open: true,
    focused_acknowledgement_and_respected_moved_focus: true,
    goal_finder_paged_filtered_jumped_and_denied_foreign_id: true,
    session_signout_aborted_previous_account_requests: true,
    owner_decision_posts: 0,
  }) + "\n");
} finally {
  await browser.close();
}
