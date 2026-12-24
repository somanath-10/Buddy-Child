import { useCallback, useEffect, useLayoutEffect, useRef, useState, type MouseEvent } from "react";
import { ApiError, type OwnerApi } from "./api";
import { FEED_LIMIT, appendOlder, mergeLatest } from "./logic";
import { routeHref, type Navigate, type OwnerRoute } from "./navigation";
import { Time } from "./screens/common";

type NotificationPage = Awaited<ReturnType<OwnerApi["notifications"]>>;
type Item = NotificationPage["items"][number];

const priority: Record<string, string> = { P0: "Owner decision", P1: "Workflow outcome", P2: "Progress update" };
const stateLabels: Record<string, string> = {
  PENDING: "Pending", DISPATCHING: "Dispatching", SENT: "Sent",
  READ: "Read", RETRY_WAIT: "Waiting to retry", FAILED: "Delivery failed",
};
const channelLabels: Record<string, string> = {
  in_app: "In-app", phone_push: "Phone push (fixture)", messaging: "Messaging (fixture)",
};
const templateLabels: Record<string, string> = {
  owner_question: "Buddy needs an answer",
  action_approval: "Protected action needs review",
  goal_completed: "Goal completed",
  goal_failed: "Workflow ended",
  goal_progress: "Workflow progress",
};

function date(value: string) {
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime())
    ? "Timestamp unavailable"
    : new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(parsed);
}

function subject(item: Item): OwnerRoute | null {
  if (item.subject_kind === "owner_question") return { page: "question", id: item.subject_ref };
  if (item.subject_kind === "action_approval") return { page: "approval", id: item.subject_ref };
  return item.goal_id ? { page: "goal", id: item.goal_id } : null;
}

function formatStatus(value: string): string {
  return value.toLowerCase().replace(/_/g, " ");
}

function NotificationRow({ item, busy, onRead, navigate }: {
  item: Item; busy: boolean; onRead: (confirmed: () => void) => void; navigate: Navigate;
}) {
  const route = subject(item);
  const button = useRef<HTMLButtonElement>(null);
  const acknowledgement = useRef<HTMLSpanElement>(null);
  const transferFocus = useRef(false);
  useLayoutEffect(() => {
    if (item.read_at && transferFocus.current) {
      transferFocus.current = false;
      acknowledgement.current?.focus({ preventScroll: true });
    }
  }, [item.read_at]);
  function inspect(event: MouseEvent<HTMLAnchorElement>) {
    if (!route || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(route);
  }
  return <li className="row notification-record" data-priority={item.priority} data-open={!item.read_at}>
    <div>
      <div className="status-strip">
        <span className="status" data-tone={item.priority === "P0" ? "warning" : undefined}>
          {priority[item.priority] ?? "Notification"}
        </span>
        <span className="muted"><Time value={item.created_at} /></span>
      </div>
      <h3>{templateLabels[item.template_id] ?? (priority[item.priority] || "Notification")}</h3>
      {item.goal_status && <p className="muted">Goal state: {formatStatus(item.goal_status)}.</p>}
      <details><summary>Delivery</summary><dl className="facts">
        {item.deliveries.map(entry => <Delivery key={entry.channel} delivery={entry} />)}
      </dl></details>
    </div>
    <div className="actions">
      {route && <a className="btn" href={routeHref(route)} onClick={inspect}>
        {route.page === "question" ? "Review question" : route.page === "approval" ? "Review action" : "Open goal"}
      </a>}
      {item.read_at
        ? <span className="status" tabIndex={-1} ref={acknowledgement}>Read in app</span>
        : <button ref={button} type="button" className="btn" aria-disabled={busy}
          onClick={() => !busy && onRead(() => { transferFocus.current = document.activeElement === button.current; })}>
          {busy ? "Updating…" : "Mark as read"}
        </button>}
    </div>
  </li>;
}

function Delivery({ delivery }: { delivery: Item["deliveries"][number] }) {
  const failed = delivery.state === "FAILED" && delivery.channel !== "in_app";
  return <div>
    <dt>{channelLabels[delivery.channel] ?? "Notification channel"}</dt>
    <dd>{stateLabels[delivery.state] ?? "Status unavailable"}
      {failed ? " · Still available in app" : ""}
      {delivery.updated_at && <> · <time dateTime={delivery.updated_at}>{date(delivery.updated_at)}</time></>}
    </dd>
  </div>;
}

function clearScope(error: unknown) {
  return error instanceof ApiError && [401, 403, 404].includes(error.status);
}

export default function Notifications({ api, project, navigate }: {
  api: OwnerApi; project: { id: string; name: string }; navigate: Navigate;
}) {
  const [feed, setFeed] = useState<NotificationPage | null>(null);
  const [fetchedAt, setFetchedAt] = useState("");
  const [problem, setProblem] = useState("");
  const [pending, setPending] = useState(false);
  const [paging, setPaging] = useState(false);
  const [reading, setReading] = useState<string | null>(null);
  const busy = useRef<AbortController | null>(null);
  const pageRequest = useRef<AbortController | null>(null);
  const readRequest = useRef<AbortController | null>(null);

  const refresh = useCallback(async (manual = false) => {
    if (busy.current || readRequest.current) return;
    const controller = new AbortController();
    busy.current = controller;
    if (manual) setPending(true);
    try {
      const next = await api.notifications(project.id, undefined, controller.signal);
      if (!controller.signal.aborted) {
        setFeed(held => mergeLatest(held, next));
        setFetchedAt(new Date().toISOString());
        setProblem("");
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        if (clearScope(error)) { setFeed(null); setFetchedAt(""); }
        setProblem(clearScope(error)
          ? "This notification feed is no longer authorized. Check your project or sign in again."
          : "The server could not refresh notifications. Any entries below are from the last successful check.");
      }
    } finally {
      if (busy.current === controller) busy.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }, [api, project.id]);

  useEffect(() => {
    const initial = setTimeout(() => void refresh(), 0);
    const tick = window.setInterval(() => { if (!document.hidden && navigator.onLine) void refresh(); }, 6000);
    const online = () => void refresh();
    window.addEventListener("online", online);
    return () => {
      clearTimeout(initial);
      window.clearInterval(tick);
      window.removeEventListener("online", online);
      busy.current?.abort();
      pageRequest.current?.abort();
      readRequest.current?.abort();
      busy.current = pageRequest.current = readRequest.current = null;
    };
  }, [refresh]);

  const cursor = feed?.next_cursor;
  const full = (feed?.items.length ?? 0) >= FEED_LIMIT;
  async function loadMore() {
    if (!cursor || full || pageRequest.current) return;
    const controller = new AbortController();
    pageRequest.current = controller;
    setPaging(true);
    try {
      const next = await api.notifications(project.id, cursor, controller.signal);
      if (!controller.signal.aborted) {
        setFeed(held => appendOlder(held, cursor, next));
        setProblem("");
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        if (clearScope(error)) { setFeed(null); setFetchedAt(""); }
        setProblem("Could not load older notifications. Try again if the project is still available.");
      }
    } finally {
      if (pageRequest.current === controller) pageRequest.current = null;
      if (!controller.signal.aborted) setPaging(false);
    }
  }

  async function read(id: string, confirmed: () => void) {
    if (readRequest.current) return;
    busy.current?.abort();
    busy.current = null;
    setPending(false);
    const controller = new AbortController();
    readRequest.current = controller;
    setReading(id);
    try {
      const item = await api.readNotification(project.id, id, controller.signal);
      if (item.notification_id !== id || item.project_id !== project.id || !item.read_at) {
        throw new ApiError(502, "INVALID_READ_RECEIPT");
      }
      if (!controller.signal.aborted) {
        // The scoped server receipt updates the notification only; keep the result page in view.
        confirmed();
        setFeed(held => held && { ...held, items: held.items.map(entry => entry.notification_id === id ? item : entry) });
        setProblem("");
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        if (clearScope(error)) { setFeed(null); setFetchedAt(""); }
        setProblem("Read acknowledgement not confirmed. Refresh the feed before trying again.");
      }
    } finally {
      if (readRequest.current === controller) readRequest.current = null;
      if (!controller.signal.aborted) setReading(null);
    }
  }

  const rows = feed?.items ?? [];
  const unread = rows.filter(item => !item.read_at).length;
  return <section className="screen" aria-labelledby="notifications-title">
    <header className="screen-head"><div>
      <h1 id="notifications-title">Notifications</h1>
      <p>{unread > 0 && unread + " unread shown. "}Marking one as read never answers a question or approves an action.</p>
    </div></header>
    <div className="activity-pager">
      <div>
        {fetchedAt && <p className="muted">Checked <Time value={fetchedAt} /></p>}
        {problem && <p className="notice notice-risk" role="alert">{problem}</p>}
      </div>
      <button type="button" className="btn" onClick={() => void refresh(true)} disabled={pending || reading !== null}>
        {pending ? "Refreshing…" : "Refresh notifications"}
      </button>
    </div>
    {!feed && !problem ? <div className="panel empty" aria-busy="true" role="status"><p>Loading notifications from the server…</p></div>
      : feed && !rows.length ? <div className="panel empty"><h2>No notifications yet</h2><p>Owner decisions, workflow outcomes, and progress updates appear here when recorded.</p></div>
      : rows.length > 0 ? <ul className="rows panel" aria-label="Notifications by priority">
        {rows.map(item => <NotificationRow key={item.notification_id} item={item}
          busy={reading === item.notification_id} onRead={confirmed => void read(item.notification_id, confirmed)} navigate={navigate} />)}
      </ul> : null}
    {cursor && full && <p className="muted">Showing the first {FEED_LIMIT} notifications. Older entries are not listed here.</p>}
    {cursor && !full && <button type="button" className="btn" onClick={() => void loadMore()} disabled={paging}>
      {paging ? "Loading older notifications…" : "Load older notifications"}
    </button>}
  </section>;
}
