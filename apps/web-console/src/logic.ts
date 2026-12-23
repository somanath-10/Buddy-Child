// Pure owner-console decisions, kept free of React and the network so they can be tested directly.
import type { ActionPreview, ActionReceipt, InboxItem, Notification, Page, RevokeEffect, Suggestion } from "./api";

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
