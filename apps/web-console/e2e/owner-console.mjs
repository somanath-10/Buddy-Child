/* Disposable loopback-only browser acceptance. API responses are never mocked. */
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { chromium } from "playwright-core";

const io = createInterface({ input: process.stdin, crlfDelay: Infinity })[Symbol.asyncIterator]();
const first = await io.next();
assert(!first.done);
const cfg = JSON.parse(first.value);
const url = new URL(cfg.origin);
assert.equal(url.hostname, "127.0.0.1");
assert.equal(url.protocol, "http:");
assert.match(cfg.token, /^[\w.-]{20,}$/);
async function control(op, args = {}) {
  process.stdout.write(JSON.stringify({ op, args }) + "\n");
  const packet = await io.next();
  assert(!packet.done, "fixture stopped before replying");
  const envelope = JSON.parse(packet.value);
  assert(!envelope.error, `fixture operation ${op}: ${envelope.error}`);
  return envelope.value;
}
async function api(path, { token = cfg.token, project = cfg.project, method = "GET", body, key } = {}) {
  assert(path.startsWith("/api/v1/"));
  const endpoint = new URL(path, cfg.origin);
  if (project) endpoint.searchParams.set("project_id", project);
  const headers = { Authorization: `Bearer ${token}`, Origin: cfg.origin };
  if (body) headers["Content-Type"] = "application/json";
  if (key) headers["Idempotency-Key"] = key;
  const response = await fetch(endpoint, {
    method, headers, body: body && JSON.stringify(body), redirect: "error", signal: AbortSignal.timeout(5000),
  });
  return { status: response.status, data: await response.json() };
}
async function until(read, predicate, label, timeout = 22000) {
  const end = Date.now() + timeout;
  do {
    const value = await read();
    if (predicate(value)) return value;
    await new Promise(resolve => setTimeout(resolve, 120));
  } while (Date.now() < end);
  assert.fail(`Timed out: ${label}`);
}
const b = await chromium.launch({
  executablePath: cfg.target || undefined,
  headless: true,
  args: ["--disable-background-networking", "--disable-sync"],
});
try {
  const external = [];
  const dialog = [];
  const errors = [];
  async function world(opts = {}) {
    const ctx = await b.newContext({ viewport: { width: 1440, height: 980 }, ...opts });
    await ctx.route("**/*", route => {
      const dest = new URL(route.request().url());
      if (dest.origin === cfg.origin || dest.protocol === "data:" || dest.protocol === "blob:") return route.continue();
      external.push(dest.origin);
      return route.abort("blockedbyclient");
    });
    const pg = await ctx.newPage();
    pg.setDefaultTimeout(10000);
    pg.on("dialog", popup => { dialog.push(popup.type()); void popup.dismiss(); });
    pg.on("pageerror", e => errors.push(e.message));
    return [ctx, pg];
  }
  const [ctx, page] = await world();
  const role = (kind, name, within = page) => within.getByRole(kind, { name, exact: typeof name === "string" });
  const click = async (name, within = page) => role("button", name, within).first().click();
  const go = (route, pg = page) => pg.goto(cfg.origin + "/#" + route, { waitUntil: "commit" });
  const section = name => role("heading", name).first().waitFor({ state: "visible" });
  async function signIn(pg, token) {
    await pg.goto(cfg.origin + "/", { waitUntil: "domcontentloaded" });
    const access = pg.getByLabel(/Owner (access )?token/);
    await access.fill(token);
    await role("button", "Sign in", pg).click();
    await role("navigation", "Workspace", pg).waitFor({ state: "visible" });
    assert.equal(await access.count(), 0);
  }
  const ref = () => new URL(page.url()).hash.split("/").at(-1);
  const screenshot = (pg, file) => pg.screenshot({ path: join(cfg.screenshots, file), animations: "disabled" });
  const state = goal => api(`/api/v1/goals/${goal}`);
  const exactQuestions = goal => api(`/api/v1/goals/${goal}/questions`);
  const exactActions = goal => api(`/api/v1/goals/${goal}/actions`);
  const activeAction = (goal, op) => until(async () => {
    const listing = await exactActions(goal);
    assert.equal(listing.status, 200);
    const details = await Promise.all(listing.data.items.map(x => api(`/api/v1/actions/${x.action_id}`)));
    return details.find(x => x.status === 200 && x.data.action.payload.operation === op)?.data;
  }, Boolean, `protected ${op} proposal`);
  const expectedGoal = (goal, status) => until(() => state(goal), x => x.status === 200 && x.data.status === status, `goal ${status}`);
  const waitRef = view => page.waitForURL(new RegExp(`#${view}/[a-f0-9-]+$`)).then(ref);
  const seen = (method, path) => page.waitForRequest(q => new URL(q.url()).pathname === path && q.method() === method);
  const decisionBody = (action, decision = "approve") => ({
    schema_version: 2,
    approval_id: randomUUID(),
    action_id: action.action.action_id,
    action_hash: action.action_hash,
    project_id: action.action.project_id,
    actor_scope_id: action.action.actor_scope_id,
    expected_version: action.version,
    policy_version: action.policy_version,
    expires_at: action.expires_at,
    decision,
  });
  async function duplicate(request) {
    const parsed = new URL(request.url());
    const idem = await request.headerValue("idempotency-key");
    assert(idem, "protected mutation requires idempotency");
    return api(parsed.pathname, {
      method: request.method(), body: request.postDataJSON(), key: idem,
      project: parsed.searchParams.get("project_id"),
    });
  }
  async function chooseQuestion(view) {
    const named = role("radio", /Continue/i).first();
    if (await named.count()) {
      await named.check();
    } else {
      const choices = page.locator("[data-testid=question-review] select").first();
      if (await choices.count()) await choices.selectOption("continue");
      else {
        const option = role("button", /^Continue$/i).first();
        await option.click();
      }
    }
    const observed = seen("POST", `/api/v1/questions/${view.question_id}/answer`);
    await click("Answer question");
    const confirmation = role("button", "Confirm decision").first();
    if (await confirmation.isVisible()) await confirmation.click();
    return observed;
  }
  async function actionUI(id, verb) {
    const title = role("button", verb).first();
    await title.waitFor({ state: "visible" });
    const path = `/api/v1/actions/${id}/${verb === "Revoke approval" ? "revoke" : "approval"}`;
    const pending = seen("POST", path);
    await title.click();
    const confirm = role("button", "Confirm decision").first();
    await confirm.waitFor({ state: "visible" });
    await confirm.click();
    return pending;
  }
  async function cancelUI(goal) {
    const pending = seen("POST", `/api/v1/goals/${goal}/cancel`);
    await click("Cancel goal");
    const confirm = role("button", /Confirm cancel/i).first();
    if (await confirm.isVisible()) await confirm.click();
    await pending;
  }
  async function crossScope(goal) {
    const blocked = await api(`/api/v1/goals/${goal}`, { token: cfg.other, project: cfg.project });
    assert.equal(blocked.status, 404);
    const [foreign, pg] = await world({ viewport: { width: 390, height: 844 } });
    await signIn(pg, cfg.other);
    assert.equal(await pg.getByLabel("Project").inputValue(), cfg.otherProject);
    await go(`goal/${goal}`, pg);
    await pg.getByText(/unavailable in the selected project/i).first().waitFor();
    assert.equal(await pg.getByTestId("artifact-preview").count(), 0);
    await foreign.close();
  }

  let result;
  if (cfg.mode === "desk") {
    await page.goto(cfg.origin + "/");
    const tokenField = page.getByLabel(/Owner (access )?token/);
    await tokenField.fill("invalid-synthetic-token");
    await click("Sign in");
    await role("alert", undefined).first().waitFor();
    await signIn(page, cfg.token);
    assert.equal(await page.getByLabel("Project").inputValue(), cfg.project);
    const [keep, dismiss, hostile] = cfg.inboxIds;
    await go(`inbox/${hostile}`);
    const escaped = page.getByTestId("inbox-suggestion").getByText(cfg.xss, { exact: true });
    await escaped.waitFor();
    assert.equal(await page.getByTestId("inbox-suggestion").locator("img").count(), 0);
    assert.equal(await page.evaluate(() => window.__buddyUnsafe), undefined);
    await go(`inbox/${dismiss}`);
    await click("Dismiss suggestion");
    await page.getByTestId("inbox-suggestion").getByText(/Dismissed/i, { exact: true }).waitFor();
    assert.equal(await control("goal-count"), 0);
    await go(`inbox/${keep}`);
    const keepSuggestion = await api(`/api/v1/inbox/${keep}/suggestions`);
    assert.equal(keepSuggestion.status, 200);
    const suggestionId = keepSuggestion.data.items[0].id;
    const acceptPending = seen("POST", `/api/v1/suggestions/${suggestionId}/decision`);
    await click("Accept to draft");
    const draft = await waitRef("draft");
    const accept = await acceptPending;
    const acceptedAgain = await duplicate(accept);
    assert([200, 201, 202].includes(acceptedAgain.status));
    assert.equal(acceptedAgain.data.draft_id, draft);
    await page.getByText("Source provenance · untrusted", { exact: true }).waitFor();
    assert.equal(await control("goal-count"), 0, "acceptance never commits");
    await page.getByLabel("Intent").selectOption("review_repository");
    await page.getByLabel("Repository target").fill("demo");
    await page.getByLabel("Acceptance criteria (one per line)").fill("manifest_present\nartifact_hash_verified");
    assert(await role("button", "Commit goal").isDisabled());
    await click("Save draft");
    await until(() => role("button", "Commit goal").isEnabled(), Boolean, "saved explicit review");
    await click("Commit goal");
    assert.equal(await control("goal-count"), 0, "explicit second confirmation");
    const commit = seen("POST", "/api/v1/goals");
    await click("Confirm commit");
    const goal = await waitRef("goal");
    const committedAgain = await duplicate(await commit);
    assert([200, 202].includes(committedAgain.status));
    assert.equal(committedAgain.data.goal_id, goal);
    assert.equal(await control("goal-count"), 1);
    const questions = await until(() => exactQuestions(goal),
      x => x.status === 200 && x.data.items.some(q => q.state === "OPEN"), "real workflow question");
    const question = questions.data.items.find(q => q.state === "OPEN");
    await go("desk");
    await section("Questions");
    await section("Approvals");
    const headings = await page.locator("h2").allTextContents();
    assert(headings.indexOf("Questions") < headings.indexOf("Approvals"));
    await screenshot(page, "P12-desktop-priority-desk.png");
    // Reading a real in-app notification never answers the still-open question
    // or removes its priority review link from the Desk.
    await go("notifications");
    await section("Notifications");
    const list = await until(() => api("/api/v1/notifications"),
      x => x.status === 200 && x.data.items.some(n => n.subject_kind === "owner_question"), "durable question notification");
    const notice = list.data.items.find(item => item.subject_kind === "owner_question");
    const questionNotice = page.locator("li.notification-record").filter({ hasText: "Buddy needs an answer" });
    await questionNotice.getByRole("button", { name: "Mark as read" }).click();
    await questionNotice.getByText("Read in app", { exact: true }).waitFor();
    assert.equal((await exactQuestions(goal)).data.items[0].state, "OPEN");
    await go("desk");
    await page.locator("section").filter({ has: role("heading", "Questions") })
      .getByRole("button", { name: "Open review" }).first().waitFor();
    await go(`question/${question.question_id}`);
    await page.getByTestId("question-review").waitFor();
    assert.equal(await role("button", "Approve exact action").count(), 0);
    const staleQuestion = await api(`/api/v1/questions/${question.question_id}/answer`, {
      method: "POST",
      body: { expected_version: question.version, decision_digest: "0".repeat(64), response_kind: "choice", choice_id: "continue" },
      key: randomUUID(),
    });
    assert([409, 410].includes(staleQuestion.status));
    await control("pause-worker");
    const request = await chooseQuestion(question);
    const double = await duplicate(request);
    assert([200, 202].includes(double.status));
    const crossQuestion = await api(`/api/v1/questions/${question.question_id}/answer`, {
      token: cfg.other, method: "POST", body: request.postDataJSON(), key: randomUUID(),
    });
    assert.equal(crossQuestion.status, 404);
    await control("resume-worker");
    await expectedGoal(goal, "COMPLETED");
    const complete = await control("checks", { goal_id: goal });
    assert.equal(complete.questions, 1);
    assert.deepEqual(complete.actions, []);
    await crossScope(goal);
    await go("notifications");
    await section("Notifications");
    const read = await until(() => api("/api/v1/notifications"),
      x => x.status === 200 && x.data.items.some(n => n.notification_id === notice.notification_id && n.read_at), "authoritative read receipt after restart");
    assert(read.data.items.some(n => n.notification_id === notice.notification_id && n.read_at));
    await questionNotice.getByRole("link", { name: "Review question" }).click();
    await page.getByTestId("question-review").waitFor();
    assert.equal(await role("button", "Answer question").count(), 0);
    assert.equal((await control("checks", { goal_id: goal })).questions, 1);
    assert.equal(await control("goal-count"), 1);

    await go("draft");
    await section("Create a draft");
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      await page.emulateMedia({ reducedMotion: "reduce" });
      assert.equal(await page.evaluate(() => matchMedia("(prefers-reduced-motion: reduce)").matches), true);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      const focused = await page.evaluate(() => {
        document.activeElement?.blur();
        return document.documentElement.scrollWidth;
      });
      assert(focused <= width + 1);
      for (let step = 0; step < 18; step++) {
        if (await page.evaluate(() => document.activeElement?.textContent?.trim() === "Skip to main content")) break;
        await page.keyboard.press("Tab");
      }
      assert.equal(await page.evaluate(() => document.activeElement?.textContent?.trim()), "Skip to main content");
      const focus = await role("link", "Skip to main content").evaluate(el => el.matches(":focus-visible"));
      assert(focus, "keyboard focus indicator is enabled");
      await page.keyboard.press("Enter");
      assert.equal(await page.evaluate(() => document.activeElement?.id), "desk-main");
      const durations = await page.locator(".view-transition").evaluate(el => {
        const cs = getComputedStyle(el);
        return [cs.animationDuration, cs.transitionDuration].join(",").split(",")
          .map(x => Number.parseFloat(x) * (x.trim().endsWith("ms") ? 1 : 1000));
      });
      assert(durations.every(value => value <= 20));
      await screenshot(page, `P12-responsive-${width}.png`);
    }
    result = {
      explicit_inbox_draft_and_one_commit: true,
      question_resumed_after_real_worker_restart: true,
      escaped_source_rendered_as_text: true,
      viewport_widths_exercised: [1440, 390, 320],
      browser_keyboard_focus_and_reduced_motion: true,
      authoritative_notification_read: true,
      exact_cross_owner_denial: true,
    };
  } else {
    await signIn(page, cfg.token);
    const goal = await control("seed-runtime");
    const branch = await activeAction(goal, "github.publish_branch");
    const branchId = branch.action.action_id;
    await go(`approval/${branchId}`);
    await page.getByTestId("action-review").waitFor();
    await page.getByText(branch.action_hash, { exact: true }).waitFor();
    assert.equal(await role("button", "Answer question").count(), 0);
    const bad = { ...decisionBody(branch), action_hash: "0".repeat(64) };
    const stale = await api(`/api/v1/actions/${branchId}/approval`, { method: "POST", body: bad, key: randomUUID() });
    assert([409, 410, 422].includes(stale.status));
    await screenshot(page, "P12-desktop-protected-review.png");
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      for (const hash of [branch.action_hash, branch.action.payload.artifact_sha256]) {
        const exact = page.getByTestId("action-review").getByText(hash, { exact: true }).first();
        await exact.waitFor();
        assert(await exact.evaluate(el => {
          const panel = el.closest(".panel").getBoundingClientRect();
          const range = document.createRange();
          range.selectNodeContents(el);
          return [...range.getClientRects()].every(rect =>
            rect.left >= panel.left && rect.right <= panel.right && rect.right <= innerWidth + 1);
        }), `long action/artifact hash fits within ${width}px layout`);
      }
      await page.screenshot({
        path: join(cfg.screenshots, `P12-phone-protected-${width}.png`),
        animations: "disabled",
        fullPage: true,
      });
    }
    await page.setViewportSize({ width: 1440, height: 980 });
    const branchRequest = await actionUI(branchId, "Approve exact action");
    const branchReplay = await duplicate(branchRequest);
    assert([200, 202].includes(branchReplay.status));
    const pull = await activeAction(goal, "github.create_pull_request");
    const pullId = pull.action.action_id;
    assert.notEqual(branch.action_hash, pull.action_hash);
    assert.equal((await control("checks", { goal_id: goal })).effects.length, 1);
    await go(`approval/${pullId}`);
    await page.getByText(pull.action_hash, { exact: true }).waitFor();
    await control("hold-relay");
    await actionUI(pullId, "Approve exact action");
    await until(() => api(`/api/v1/actions/${pullId}`), x => x.status === 200 && x.data.state === "APPROVED", "exact PR approval before hold");
    await actionUI(pullId, "Revoke approval");
    await until(() => api(`/api/v1/actions/${pullId}`), x => x.status === 200 && x.data.state === "REVOKED", "revoked PR");
    await control("resume-relay");
    await expectedGoal(goal, "PARTIAL");
    await go(`goal/${goal}`);
    await page.getByTestId("goal-status").getByText("Partial", { exact: true }).waitFor();
    await click("Artifacts");
    await section("Artifacts");
    const verified = await api(`/api/v1/goals/${goal}/verification`);
    assert.equal(verified.status, 200);
    const branchArtifact = verified.data.receipts.find(r => r.operation === "github.publish_branch").artifact_id;
    const artifact = page.locator("li").filter({ hasText: branchArtifact }).getByRole("button", { name: "Inspect artifact" }).first();
    await artifact.click();
    const preview = page.getByTestId("artifact-preview");
    await click("View verified text", preview);
    await preview.locator("pre").waitFor();
    assert.match(await preview.locator("pre").innerText(), /calc|diff|patch/i);
    await click("Verification");
    await section("Verification");
    await page.getByTestId("verification").getByText("github.publish_branch", { exact: true }).waitFor();
    await click("Learning (L0)");
    await section("Learning (L0)");
    const firstKnown = await control("checks", { goal_id: goal });
    assert.deepEqual(firstKnown.effects, [["github.publish_branch"]]);
    assert.deepEqual(firstKnown.actions.sort(), [
      ["github.create_pull_request", "REVOKED", 2],
      ["github.publish_branch", "APPROVED", 1],
    ]);

    const expired = await control("seed-runtime");
    const expiredBranch = await activeAction(expired, "github.publish_branch");
    const expiredId = expiredBranch.action.action_id;
    await go(`approval/${expiredId}`);
    await page.getByText(expiredBranch.action_hash, { exact: true }).waitFor();
    await control("expire-action", { action_id: expiredId });
    const expiredResult = await api(`/api/v1/actions/${expiredId}/approval`, {
      method: "POST", body: decisionBody(expiredBranch), key: randomUUID(),
    });
    assert([409, 410].includes(expiredResult.status));
    await click("Refresh from server");
    await page.getByTestId("action-review").getByText("Expired", { exact: true }).waitFor();
    assert.deepEqual((await control("checks", { goal_id: expired })).effects, []);

    const unknown = await control("seed-runtime", { ambiguous: true });
    const unknownBranch = await activeAction(unknown, "github.publish_branch");
    const unknownId = unknownBranch.action.action_id;
    await go(`approval/${unknownId}`);
    await actionUI(unknownId, "Approve exact action");
    await expectedGoal(unknown, "UNCERTAIN");
    await go(`goal/${unknown}`);
    await page.getByTestId("goal-status").getByText("Uncertain", { exact: true }).waitFor();
    await ctx.setOffline(true);
    await click("Refresh from server", page.getByTestId("goal-status"));
    await page.getByText(/Last verified snapshot is shown/i).first().waitFor();
    await ctx.setOffline(false);
    await click("Refresh from server", page.getByTestId("goal-status"));
    await cancelUI(unknown);
    await control("release-reconciliation");
    await expectedGoal(unknown, "REQUIRES_REVIEW");
    await page.getByTestId("goal-status").getByText("Requires review", { exact: true }).waitFor();
    assert.deepEqual((await control("checks", { goal_id: unknown })).effects, []);
    await crossScope(goal);
    result = {
      exact_action_hashes_reviewed: 2,
      stale_hash_and_expired_grant_denied: true,
      replay_preserved_one_exact_approval: true,
      revoked_pr_no_effect_branch_retained: true,
      uncertain_cancel_reconnected_requires_review: true,
      actual_scoped_artifact_preview: true,
      protected_hash_layout_widths: [320, 390],
    };
  }
  assert.deepEqual(external, [], "console must never request an external origin");
  assert.deepEqual(dialog, [], "untrusted text did not trigger browser execution");
  assert.deepEqual(errors, [], "no uncaught browser application error");
  process.stdout.write(JSON.stringify({ result }) + "\n");
} finally {
  await b.close();
  process.stdin.destroy();
}
