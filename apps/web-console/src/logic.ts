// Pure owner-console decisions, kept free of React and the network so they can be tested directly.
import type {
  ActionPreview, ActionReceipt, InboxItem, Notification, Page, Plan, Question, RevokeEffect, Suggestion, Timeline,
} from "./api";

type Failure = { status: number; code: string };

// A definitive model failure is replayed for its Idempotency-Key, so only a new key can start over.
// Anything that leaves the outcome open must keep the key: a new one could start a second inference.
export function keepsDraftKey({ status, code }: Failure): boolean {
  if (status === 0 || status === 429 || code === "DRAFT_REQUEST_PENDING" || code === "MODEL_CAPACITY_BUSY") return true;
  return status >= 500 && !code.startsWith("MODEL_");
}

type Loadable<T> = { data?: T; error?: unknown; loading: boolean };
export type ViewState = "loading" | "unavailable" | "empty" | "ready";
// "Nothing here" is a claim about the server, so it needs data that was actually loaded.
export function viewState<T>(resource: Loadable<T>, items: (data: T) => readonly unknown[]): ViewState {
  if (resource.data !== undefined) return items(resource.data).length ? "ready" : "empty";
  return resource.loading ? "loading" : "unavailable";
}

// The goal's lists wait for its workflow state, then load once. A definite refusal still opens them;
// a rate limit or lost connection would fail them too, so they wait for the workflow's next read.
export function workflowSettled({ data, error }: Loadable<unknown>): boolean {
  if (data !== undefined) return true;
  if (!error) return false;
  const status = (error as Partial<Failure>).status;
  return status !== 0 && status !== 429;
}

export const INBOX_SEARCH_PAGES = 10;
export type InboxSearch = { item?: InboxItem; exhausted: boolean };
// Follow the server's cursors. `start` is null when the pages already seen were the whole inbox.
export async function findInboxItem(
  id: string, start: string | null | undefined, read: (cursor?: string) => Promise<Page<InboxItem>>,
): Promise<InboxSearch> {
  let cursor = start;
  const visited = new Set<string>();
  for (let count = 0; count < INBOX_SEARCH_PAGES && cursor !== null; count += 1) {
    const page = await read(cursor);
    const item = page.items.find(entry => entry.id === id);
    if (item) return { item, exhausted: false };
    cursor = page.next_cursor;
    if (cursor !== null) {
      if (visited.has(cursor)) return { exhausted: false };
      visited.add(cursor);
    }
  }
  return { exhausted: cursor === null };
}

const CURRENT_SUGGESTION = new Set<string>(["SUGGESTED", "ACCEPTED", "DISMISSED"]);
// Expired suggestions are not listed. The server still refuses an item that was already decided.
export function canSuggest(item: InboxItem | undefined, suggestions: Loadable<{ items: Suggestion[] }>): boolean {
  if (item?.status === "NEW") return true;
  return item?.status === "SUMMARIZED" && !suggestions.loading && !suggestions.error && suggestions.data !== undefined
    && !suggestions.data.items.some(entry => CURRENT_SUGGESTION.has(entry.status));
}

// Success is terminal, so a receipt that proved it stays proof through a later failed read.
// Every other case, including no readable receipt, leaves the owner able to revoke.
export function canRevoke(preview: ActionPreview | undefined, expired: boolean, receipt: ActionReceipt | undefined): boolean {
  if (!preview || expired || preview.state !== "APPROVED") return false;
  return !(receipt?.action_hash === preview.action_hash && receipt.state === "SUCCEEDED");
}

// A revoke stops later sends but never one that had already started, so say which it was.
export function revokeNotice(effect: RevokeEffect | undefined): string | undefined {
  switch (effect) {
    case "NOT_STARTED": return "Approval revoked before any send started.";
    case "FAILED": return "Approval revoked. An earlier send failed with no effect, and no new send will start.";
    case "EXECUTING": return "Approval revoked, but the send had already started; check the receipt.";
    case "SUCCEEDED": return "Approval revoked, but the send had already finished; check the receipt.";
    case "UNKNOWN": return "Approval revoked, but whether the send took effect is not known yet; check the receipt.";
    default: return undefined;
  }
}

export const FEED_LIMIT = 200;
function bounded(items: Notification[], next: string | null): Page<Notification> {
  if (items.length <= FEED_LIMIT) return { items, next_cursor: next };
  const kept = items.slice(0, FEED_LIMIT);
  return { items: kept, next_cursor: kept[FEED_LIMIT - 1].notification_id };
}
// The server orders the feed. A refreshed first page leads, and rows it pushed out stay behind it.
export function mergeLatest(held: Page<Notification> | null, latest: Page<Notification>): Page<Notification> {
  if (!held || latest.next_cursor === null) return latest;
  const before = new Map(held.items.map(item => [item.notification_id, item.created_at]));
  // Without an unmoved row in common there may be unread rows between the two, so start again.
  if (!latest.items.some(item => before.get(item.notification_id) === item.created_at)) return latest;
  const fresh = new Set(latest.items.map(item => item.notification_id));
  return bounded([...latest.items, ...held.items.filter(item => !fresh.has(item.notification_id))], held.next_cursor);
}
export function appendOlder(held: Page<Notification> | null, cursor: string, older: Page<Notification>): Page<Notification> | null {
  // A refresh may have restarted the feed while this page was in flight.
  if (!held || held.next_cursor !== cursor) return held;
  const seen = new Set(held.items.map(item => item.notification_id));
  return bounded([...held.items, ...older.items.filter(item => !seen.has(item.notification_id))], older.next_cursor);
}

const MINUTE = 60_000, HOUR = 60 * MINUTE, DAY = 24 * HOUR;
const count = (value: number, unit: string) => value + " " + unit + (value === 1 ? "" : "s");
function span(ms: number): string {
  if (ms < HOUR) return count(Math.floor(ms / MINUTE), "minute");
  return ms < 2 * DAY ? count(Math.floor(ms / HOUR), "hour") : count(Math.floor(ms / DAY), "day");
}
// Empty when the time is unreadable or too old for a relative form to help.
export function relativeTime(value: string, now: number): string {
  const age = now - Date.parse(value);
  if (!Number.isFinite(age) || age >= 14 * DAY || age < -MINUTE) return "";
  return age < MINUTE ? "just now" : span(age) + " ago";
}
export function timeLeft(expires: string, now: number): { text: string; urgent: boolean } {
  const left = Date.parse(expires) - now;
  if (!Number.isFinite(left)) return { text: "Deadline unavailable", urgent: true };
  if (left <= 0) return { text: "Time is up", urgent: true };
  return { text: (left < MINUTE ? "Less than a minute" : span(left)) + " left", urgent: left < 15 * MINUTE };
}

export type GoalGroup = "active" | "check" | "done";
export function goalGroup(status: string): GoalGroup {
  if (["COMPLETED", "FAILED", "CANCELLED", "DENIED"].includes(status)) return "done";
  return ["PARTIAL", "UNCERTAIN", "REQUIRES_REVIEW", "UNKNOWN"].includes(status) ? "check" : "active";
}
export function goalSummary(status: string): string {
  switch (status) {
    case "COMMITTED": return "You committed this goal. Buddy has not started planning yet.";
    case "PLANNING": return "Buddy is planning the steps.";
    case "RUNNING": return "Buddy is working through the plan.";
    case "WAITING_OWNER": return "Buddy is paused until you decide.";
    case "VERIFYING": return "Buddy is checking the results.";
    case "CANCEL_REQUESTED": return "Buddy is stopping this goal.";
    case "UNCERTAIN": return "Buddy cannot tell yet whether an action took effect.";
    case "REQUIRES_REVIEW": return "Buddy could not settle this. Check the result yourself.";
    case "COMPLETED": return "This goal finished with verified results.";
    case "PARTIAL": return "Only part of this goal was verified.";
    case "FAILED": return "This goal did not succeed.";
    case "CANCELLED": return "This goal was stopped before it finished.";
    default: return "Buddy recorded a state this console does not know.";
  }
}
// Progress is a claim about one plan, so steps from another revision never count.
export function planProgress(plan: Plan | undefined, timeline: Timeline | undefined): { done: number; total: number } | undefined {
  if (!plan?.items.length || !timeline || timeline.plan_revision !== plan.plan_revision) return undefined;
  const finished = new Set(timeline.items.filter(item => item.status === "COMPLETED").map(item => item.task_id));
  return { done: plan.items.filter(task => finished.has(task.task_id)).length, total: plan.items.length };
}

const ENDED = new Set(["COMPLETED", "FAILED", "DENIED", "CANCELLED", "PARTIAL"]);
export type Prompt = { item: Notification; question?: Question; action?: ActionPreview };
// Reading a notification never settles its decision, so read state plays no part here.
export function openPrompts(items: Notification[]): Notification[] {
  const seen = new Set<string>();
  return items.filter(item => {
    if (!["owner_question", "action_approval"].includes(item.subject_kind) || ENDED.has(item.goal_status)
      || seen.has(item.subject_ref)) return false;
    seen.add(item.subject_ref);
    return true;
  });
}
// Only the server's own record can take a decision off the list. An unread one stays.
export function promptWaiting({ question, action }: Prompt, now: number): boolean {
  if (question) return question.state === "OPEN" && Date.parse(question.expires_at) > now;
  if (action) return action.state === "NEEDS_APPROVAL" && Date.parse(action.expires_at) > now;
  return true;
}
// One console re-reads at most this many waiting decisions a minute.
export const PROMPT_CHECKS = 6;
// `reads` holds when each recent check was sent. Unread decisions go first, then the oldest answers.
export function promptsToCheck(prompts: Notification[], checkedAt: (id: string) => number | undefined, reads: number[], now: number): Notification[] {
  const room = PROMPT_CHECKS - reads.filter(at => now - at < MINUTE).length;
  const age = (item: Notification) => checkedAt(item.subject_ref) ?? -Infinity;
  return prompts.filter(item => now - age(item) >= MINUTE)
    .sort((a, b) => age(a) === age(b) ? 0 : age(a) - age(b)).slice(0, Math.max(0, room));
}

// tests_pass only works alone, so choosing it replaces the others and the reverse.
export function toggleCriterion(text: string, name: string): string {
  const lines = text.split("\n").map(line => line.trim()).filter(Boolean);
  if (lines.includes(name)) return lines.filter(line => line !== name).join("\n");
  return (name === "tests_pass" ? [name] : [...lines.filter(line => line !== "tests_pass"), name]).join("\n");
}
