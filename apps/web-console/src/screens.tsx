import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { ApiError, freshKey, goalCommitIssue } from "./api";
import type {
  ActionDecision, ActionPayload, ActionPreview, Draft, DraftFields, Goal, InboxItem, Intent,
  Notification, OwnerApi, Project, Question, QuestionReply, Suggestion,
} from "./api";
import { routeHref, type Navigate, type OwnerRoute } from "./navigation";

export type OwnerScreenProps = { api: OwnerApi; route: OwnerRoute; project: Project; navigate: Navigate };
type Screen = Omit<OwnerScreenProps, "route">;
type Resource<T> = { key: string; data?: T; error?: unknown; loading: boolean };
const CLOSED = new Set(["COMPLETED", "FAILED", "CANCELLED", "PARTIAL", "DENIED", "REQUIRES_REVIEW"]);

function useResource<T>(key: string, loader: (signal: AbortSignal) => Promise<T>, poll = 0) {
  const read = useRef(loader);
  read.current = loader;
  const [version, setVersion] = useState(0);
  const [state, setState] = useState<Resource<T>>({ key, loading: true });
  useEffect(() => {
    let alive = true;
    let pending: AbortController | undefined;
    async function load() {
      if (pending || !alive) return;
      const run = new AbortController();
      pending = run;
      setState((old) => ({ ...(old.key === key ? old : { key }), loading: true, error: undefined }));
      try {
        const data = await read.current(run.signal);
        if (alive && !run.signal.aborted) setState({ key, data, loading: false });
      } catch (error) {
        if (alive && !run.signal.aborted) {
          const denied = error instanceof ApiError && [401, 403, 404].includes(error.status);
          setState((old) => ({ ...(old.key === key && !denied ? old : { key }), error, loading: false }));
        }
      } finally { if (pending === run) pending = undefined; }
    }
    function whenVisible() { if (document.visibilityState === "visible" && navigator.onLine) void load(); }
    void load();
    const interval = poll ? window.setInterval(whenVisible, poll) : undefined;
    if (poll) document.addEventListener("visibilitychange", whenVisible);
    window.addEventListener("online", whenVisible);
    return () => {
      alive = false;
      pending?.abort();
      if (interval !== undefined) window.clearInterval(interval);
      document.removeEventListener("visibilitychange", whenVisible);
      window.removeEventListener("online", whenVisible);
    };
  }, [key, version, poll]);
  return { ...(state.key === key ? state : { key, loading: true }), refresh: () => setVersion((n) => n + 1) };
}

type Ticket = { key: string; ownerEvent: string };
function useMutation() {
  const active = useRef(false);
  const ticket = useRef<{ scope: string; value: Ticket } | undefined>(undefined);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  function clear() { setError(undefined); }
  function resetTicket() { ticket.current = undefined; clear(); }
  async function run<T>(
    scope: string, work: (attempt: Ticket) => Promise<T>, done: (value: T) => void,
    settled?: (error: unknown) => void, keepTicket?: (error: ApiError) => boolean,
  ) {
    if (active.current) return;
    active.current = true;
    setBusy(true);
    setError(undefined);
    if (ticket.current?.scope !== scope) ticket.current = { scope, value: { key: freshKey(), ownerEvent: freshKey() } };
    try {
      const value = await work(ticket.current.value);
      ticket.current = undefined;
      if (mounted.current) done(value);
    } catch (err) {
      if (mounted.current) setError(err);
      // If a network result is ambiguous, only a deliberate retry of the exact same version retains the keys.
      if (!(err instanceof ApiError) || (err.status !== 0 && !keepTicket?.(err))) ticket.current = undefined;
      if (mounted.current) settled?.(err);
    } finally {
      active.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  return { busy, error, clear, resetTicket, run };
}

const statusWords: Record<string, string> = {
  COMMITTED: "Committed", COMPLETED: "Completed", WAITING_OWNER: "Waiting for owner", NEEDS_APPROVAL: "Needs approval",
  CANCEL_REQUESTED: "Cancel requested", REQUIRES_REVIEW: "Requires review", UNCERTAIN: "Uncertain", UNKNOWN: "Unknown",
  FAILED_DEFINITE: "Failed with no verified effect", NOT_STARTED: "Not started", MANUAL_REVIEW: "Manual review",
};
function human(value: string) {
  return statusWords[value] ?? value.replace(/[_-]+/g, " ").toLowerCase().replace(/^./, (c) => c.toUpperCase());
}
function stamp(value: string | null | undefined) {
  if (!value) return "–";
  const date = new Date(value);
  return Number.isFinite(date.valueOf()) ? date.toLocaleString() : "Unavailable";
}
function errorText(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 0) return "No response was confirmed. Check the server state before continuing.";
    if (error.status === 401) return "The owner session expired or is invalid. Sign in again.";
    if (error.status === 403 && error.code === "ORIGIN_DENIED") return "This console origin is not allowed by the local gateway.";
    if (error.status === 403 || error.status === 404) return "This record is unavailable in the selected project.";
    if (error.code === "DRAFT_REQUEST_PENDING") return "Buddy has not confirmed this draft. Retry the same request to check its status; don’t start a duplicate.";
    if (error.status === 409) {
      if (error.code === "GOAL_INTENT_UNSUPPORTED") return "The local runner supports repository review only. Edit the draft before committing.";
      if (error.code === "GOAL_TARGET_UNAVAILABLE") return "This repository target is not available to the local runner. Edit the draft to use a configured target.";
      if (error.code === "GOAL_CRITERIA_UNSUPPORTED") return "These criteria are not supported by the local runner. Edit the draft before committing.";
      if (error.code === "GOAL_RUNTIME_UNAVAILABLE") return "The local goal runner is unavailable. The draft was not committed.";
      return "The record changed or the request conflicts with current state. Refresh and review it again.";
    }
    if (error.status === 410) return "This request expired or was invalidated. No new decision was accepted.";
    if (error.status === 429) return "The local gateway is limiting requests. Wait before refreshing.";
    if (error.status === 422 || error.status === 400) return "The server did not accept that input. Check the fields.";
    if (error.code === "QUESTION_PREVIEW_UNVERIFIED") return "The question could not be verified. No answer was sent.";
    if (error.code === "QUESTION_ANSWER_UNCONFIRMED") return "Buddy did not confirm this exact answer. Check the current question state.";
    if (error.code === "ACTION_PREVIEW_UNVERIFIED") return "The action preview could not be verified. No decision was sent.";
    if (error.code === "ACTION_DECISION_UNCONFIRMED") return "The server did not confirm this exact decision. Review the current action before trying again.";
    if (error.code === "ACTION_RECEIPT_UNVERIFIED") return "This execution receipt could not be matched to the exact action.";
    if (error.code === "ARTIFACT_PROOF_MISMATCH") return "The downloaded bytes do not match the verified artifact. No preview was shown.";
    if (error.code === "ARTIFACT_NOT_TEXT") return "These verified bytes are not plain UTF-8 text; no executable preview is offered.";
    if (error.status >= 500) return "This part of the local service is unavailable. Try refreshing.";
  }
  return "This view could not load. Try refreshing from the server.";
}
function ErrorNotice({ error, refresh }: { error: unknown; refresh?: () => void }) {
  if (!error) return null;
  return <div className="notice notice-risk" role="alert"><p>{errorText(error)}</p>
    {refresh && <button className="btn" onClick={refresh}>Refresh from server</button>}</div>;
}
function Empty({ children }: { children: ReactNode }) { return <p className="empty">{children}</p>; }
function Loading() { return <p role="status" className="empty">Loading from the server…</p>; }
function Status({ value }: { value: string }) {
  const tone = ["FAILED", "FAILED_DEFINITE", "DENIED", "REVOKED", "EXPIRED"].includes(value) ? "risk"
    : ["WAITING_OWNER", "NEEDS_APPROVAL", "UNKNOWN", "UNCERTAIN", "RECONCILING", "REQUIRES_REVIEW", "PARTIAL"].includes(value) ? "wait"
      : ["COMPLETED", "SUCCEEDED", "APPROVED", "ANSWERED"].includes(value) ? "ok" : "neutral";
  return <span className={"status status-" + tone} data-state={value}>{human(value)}</span>;
}
function Heading({ eyebrow, title, summary, children }: { eyebrow: string; title: string; summary: string; children?: ReactNode }) {
  return <header className="screen-head"><div><p className="eyebrow">{eyebrow}</p><h1>{title}</h1><p>{summary}</p></div>{children}</header>;
}
function GoalCards({ list, navigate }: { list: Goal[]; navigate: Navigate }) {
  if (!list.length) return <Empty>No committed goals in this project.</Empty>;
  return <ul className="data-list">{list.map((goal) => <li className="record" key={goal.id}>
    <div><strong>{goal.target || human(goal.intent)}</strong><p>{stamp(goal.created_at)}</p></div><Status value={goal.status} />
    <button className="btn" onClick={() => navigate({ page: "goal", id: goal.id })}>Open goal</button>
  </li>)}</ul>;
}
function ItemRoute({ item, navigate }: { item: Notification; navigate: Navigate }) {
  // A notification can navigate only to an authoritative scoped resource. It does not decide anything.
  const kind = item.subject_kind.toLowerCase();
  const route: OwnerRoute = kind === "question" || kind === "owner_question"
    ? { page: "question", id: item.subject_ref }
    : kind === "approval" || kind === "action" || kind === "action_approval"
      ? { page: "approval", id: item.subject_ref } : { page: "goal", id: item.goal_id };
  return <button className="btn" onClick={() => navigate(route)}>Open review</button>;
}
function Desk({ api, project, navigate }: Screen) {
  const recent = useResource(project.id, (signal) => api.goals(project.id, undefined, signal));
  const attention = useResource(project.id, (signal) => api.notifications(project.id, undefined, signal), 10000);
  const items = attention.data?.items ?? [];
  // Marking a notification read never resolves the decision referenced by it.
  const active = items.filter((item) => !["COMPLETED", "FAILED", "DENIED", "CANCELLED", "PARTIAL"].includes(item.goal_status));
  const questions = active.filter((item) => item.subject_kind === "owner_question");
  const approvals = active.filter((item) => item.subject_kind === "action_approval");
  const group = (list: Notification[], blank: string) => list.length
    ? <ul className="data-list">{list.map((item) => <li className="record" key={item.notification_id}>
      <div><strong>{human(item.template_id)}</strong><p>{stamp(item.created_at)}</p></div><ItemRoute item={item} navigate={navigate} />
    </li>)}</ul> : <Empty>{blank}</Empty>;
  return <div className="screen stack">
    <Heading eyebrow="Owner workspace" title="Signal Desk" summary="Turn a request into a reviewed goal. Keep every decision and every verified effect in view.">
      <button className="btn btn-primary" onClick={() => navigate({ page: "draft" })}>New draft</button>
    </Heading>
    <div className="notice">Local fixture environment. External writes, voice delivery, and learning authority are not enabled here.</div>
    <ErrorNotice error={attention.error} refresh={attention.refresh} />
    <section className="panel decision-lane"><p className="eyebrow">Priority 01 · owner input</p><h2>Questions</h2>
      <p>Open a recorded prompt to load current state. Reading a notification does not answer it.</p>{attention.loading && !attention.data ? <Loading /> : group(questions, "No recent question prompts for active goals.")}
    </section>
    <section className="panel"><p className="eyebrow">Priority 02 · exact decisions</p><h2>Approvals</h2>
      <p>Open the immutable action preview before deciding.</p>{attention.loading && !attention.data ? <Loading /> : group(approvals, "No recent approval prompts for active goals.")}
    </section>
    <section className="panel"><h2>Recent goals</h2><ErrorNotice error={recent.error} refresh={recent.refresh} />
      {recent.loading && !recent.data ? <Loading /> : <GoalCards list={recent.data?.items.slice(0, 6) ?? []} navigate={navigate} />}</section>
  </div>;
}
function Goals({ api, project, navigate }: Screen) {
  const [cursors, setCursors] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const cursor = cursors.at(-1);
  const page = useResource(project.id + ":" + (cursor ?? ""), (signal) => api.goals(project.id, cursor, signal));
  const term = query.trim().toLowerCase();
  const goalRoute = { page: "goal", id: term } as const;
  const canOpen = routeHref(goalRoute) !== "#goal";
  const entries = page.data?.items ?? [];
  const matches = term ? entries.filter((goal) =>
    [goal.target, human(goal.intent), human(goal.status), goal.status, goal.id]
      .some((part) => part?.toLowerCase().includes(term)),
  ) : entries;
  function openExact(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (canOpen) navigate(goalRoute);
  }
  return <div className="screen stack"><Heading eyebrow="Run ledger" title="Goals" summary="Find a previous run and see where it stands. Only explicit commits appear here.">
    <button className="btn btn-primary" onClick={() => navigate({ page: "draft" })}>New draft</button></Heading>
    <section className="panel" aria-labelledby="goal-finder">
      <div className="section-title"><h2 id="goal-finder">Find a goal</h2><p>{project.name}</p></div>
      <form onSubmit={openExact} className="goal-search" role="search" aria-label="Find a goal">
        <label htmlFor="goal-query">Target, status, or goal ID</label>
        <div className="goal-search-controls">
          <input id="goal-query" type="search" autoComplete="off" spellCheck={false} maxLength={100}
            aria-describedby="goal-search-hint" value={query} onChange={(event) => setQuery(event.target.value)} />
          <button className="btn" type="submit" disabled={!canOpen}>Open exact ID</button>
        </div>
        <p id="goal-search-hint" className="provenance">Filters this page only. Use a full goal ID to look up a goal in this project.</p>
      </form>
      <ErrorNotice error={page.error} refresh={page.refresh} />
      <div aria-busy={page.loading}>
        {page.data && <p className="goal-page-summary provenance" role="status">
          Page {cursors.length + 1} · {matches.length} of {entries.length} shown{page.error ? " · last loaded page" : ""}
        </p>}
        {page.loading && !page.data && <Loading />}
        {page.data && (term && matches.length === 0
          ? <Empty>No matches on this page. Try another page or a full goal ID.</Empty>
          : <GoalCards list={matches} navigate={navigate} />)}
      </div>
      {(cursors.length > 0 || page.data?.next_cursor) && <nav className="actions" aria-label="Goal pages">
        <button className="btn" type="button" disabled={!cursors.length} onClick={() => setCursors((old) => old.slice(0, -1))}>Previous page</button>
        <button className="btn" type="button" disabled={!page.data?.next_cursor || page.loading || Boolean(page.error)} onClick={() => {
          const next = page.data?.next_cursor;
          if (next) setCursors((old) => [...old, next]);
        }}>Next page</button>
      </nav>}
    </section></div>;
}
function NewDraft({ api, project, navigate }: Screen) {
  const [words, setWords] = useState("");
  const mutation = useMutation();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const submitted = words.trim();
    if (!submitted || mutation.busy) return;
    void mutation.run("create-draft:" + project.id, ({ key }) => api.createDraft(project.id, submitted, key),
      (draft) => navigate({ page: "draft", id: draft.id }), undefined,
      (error) => error.code === "DRAFT_REQUEST_PENDING" || error.status >= 500);
  }
  return <div className="screen stack">
    <Heading eyebrow="Author · review · commit" title="Create a draft" summary="Write what you want Buddy to do. A draft cannot start a workflow." />
    <form className="panel stack" data-testid="draft-form" onSubmit={submit}>
      <label htmlFor="owner-request">Owner request</label>
      <textarea id="owner-request" rows={5} required maxLength={4000} value={words} disabled={mutation.busy}
        onChange={(event) => { mutation.resetTicket(); setWords(event.target.value); }} placeholder="Review my demo repo. Do not deploy." />
      <p className="provenance">Project: {project.name}. Deployment is outside this fixture scope.</p>
      <ErrorNotice error={mutation.error} />
      <div className="actions"><button className="btn btn-primary" disabled={!words.trim() || mutation.busy}>Create draft</button>
        {mutation.busy && <p role="status">Preparing a draft…</p>}</div>
    </form>
  </div>;
}
function EditDraft({ api, project, navigate, id }: Screen & { id: string }) {
  const result = useResource(project.id + id, (signal) => api.draft(project.id, id, signal));
  if (!result.data) return <div className="screen stack">
    <Heading eyebrow="Author · review · commit" title="Review draft" summary="Review the scope before starting work." />
    {result.loading && <Loading />}<ErrorNotice error={result.error} refresh={result.refresh} />
  </div>;
  return <DraftReview key={result.data.id + ":" + result.data.version} api={api} project={project}
    navigate={navigate} draft={result.data} refresh={result.refresh} />;
}
function DraftReview({ api, project, navigate, draft, refresh }: Screen & { draft: Draft; refresh: () => void }) {
  const mutation = useMutation();
  const [intent, setIntent] = useState(draft.intent);
  const [target, setTarget] = useState(draft.target ?? "");
  const [criteria, setCriteria] = useState(draft.criteria.join("\n"));
  const [confirm, setConfirm] = useState(false);
  // This is advisory when a scoped fixture advertises options. The locked POST still authorizes the exact draft.
  const options = useResource(project.id + ":" + draft.status, signal =>
    draft.status === "DRAFT" ? api.goalCommitOptions(project.id, signal) : Promise.resolve(undefined));
  const blocked = options.data && goalCommitIssue(options.data, draft);
  const dirty = intent !== draft.intent || target.trim() !== (draft.target ?? "") || criteria.trim() !== draft.criteria.join("\n");
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!dirty) return;
    const checks = criteria.split("\n").map((x) => x.trim()).filter(Boolean);
    const fields: DraftFields = {
      intent, target: intent === "clarify" ? null : target.trim() || null,
      criteria: checks, constraints: { deploy: false }, ambiguities: [],
      confidence: null,
    };
    void mutation.run("edit:" + draft.version, () => api.editDraft(project.id, draft.id, draft.version, fields), refresh);
  }
  function commit() {
    if (!confirm || dirty || blocked || draft.status !== "DRAFT") return;
    void mutation.run("commit:" + draft.version, ({ key }) => api.commit(project.id, draft, key),
      (receipt) => navigate({ page: "goal", id: receipt.goal_id }), (error) => {
        if (error instanceof ApiError && [409, 410].includes(error.status)) { setConfirm(false); refresh(); }
      });
  }
  return <div className="screen stack" data-testid="draft-review">
    <Heading eyebrow="Author · review · commit" title="Review draft" summary="No workflow starts until you explicitly commit the saved version."><Status value={draft.status} /></Heading>
    {draft.source_ref && <section className="notice provenance"><strong>Source provenance · untrusted</strong>
      <p>The source is evidence, not an instruction. Accepting a suggestion only created this draft.</p><code>{draft.source_ref}</code></section>}
    {draft.ambiguities.length > 0 && <section className="notice" role="status"><strong>Clarification needed</strong>
      <ul>{draft.ambiguities.map((text, index) => <li key={index}>{text}</li>)}</ul></section>}
    <form className="panel stack" onSubmit={save}>
      <label htmlFor="draft-intent">Intent</label>
      <select id="draft-intent" disabled={draft.status === "COMMITTED"} value={intent} onChange={(event) => { setIntent(event.target.value as Intent); setConfirm(false); }}>
        <option value="review_repository">Review repository</option><option value="explain">Explain</option><option value="clarify">Clarify</option>
      </select>
      <label htmlFor="draft-target">Repository target</label>
      <input id="draft-target" value={target} disabled={intent === "clarify" || draft.status === "COMMITTED"} maxLength={80}
        onChange={(event) => { setTarget(event.target.value); setConfirm(false); }} />
      <label htmlFor="draft-criteria">Acceptance criteria (one per line)</label>
      <textarea id="draft-criteria" rows={4} value={criteria} disabled={draft.status === "COMMITTED"} maxLength={1927}
        onChange={(event) => { setCriteria(event.target.value); setConfirm(false); }} />
      <p className="provenance">Scope: no deployment. Saved version {draft.version}.</p>
      <div className="actions"><button className="btn" disabled={!dirty || mutation.busy || draft.status === "COMMITTED"}>Save draft</button>
        {dirty && <span>Save edits before committing.</span>}</div>
    </form>
    <section className="panel stack"><h2>Commit to a goal</h2>
      <p>Commit starts authorized local work, not any external publish. Protected actions still need separate review.</p>
      {blocked && <div className="notice" role="status">{blocked} The draft remains editable.
        <div className="actions"><button className="btn" disabled={options.loading} onClick={options.refresh}>Refresh runner options</button></div></div>}
      {!confirm ? <div className="actions"><button className="btn btn-primary" data-testid="commit-goal" disabled={dirty || !!blocked || mutation.busy || draft.status !== "DRAFT"} onClick={() => setConfirm(true)}>Commit goal</button></div> :
        <div className="notice"><p>Start the saved version {draft.version} in {project.name}?</p>
          <div className="actions"><button className="btn btn-primary" disabled={dirty || !!blocked || mutation.busy} onClick={commit}>Confirm commit</button>
            <button className="btn" disabled={mutation.busy} onClick={() => setConfirm(false)}>Back to review</button></div></div>}
      <ErrorNotice error={mutation.error} refresh={refresh} />
    </section>
  </div>;
}
function Inbox({ api, project, navigate, id }: Screen & { id?: string }) {
  const [cursor, setCursor] = useState<string>();
  const page = useResource(project.id + (cursor ?? ""), (signal) => api.inbox(project.id, cursor, signal));
  return <div className="screen stack">
    <Heading eyebrow="Provenance" title="Inbox" summary="Sources are untrusted data. A suggestion never runs a tool or starts a goal." />
    <ErrorNotice error={page.error} refresh={page.refresh} />
    <section className="panel"><p className="provenance">Untrusted source · owner review required</p>
      {page.loading && !page.data ? <Loading /> : !page.data?.items.length ? <Empty>No inbox items in this project.</Empty> :
        <ul className="data-list">{page.data.items.map((item) => <li className="record" key={item.id}>
          <div><strong>{human(item.channel)} · {item.provider}</strong><p>{stamp(item.received_at)} · {item.attachment_count} attachment(s)</p></div>
          <Status value={item.status} /><button className="btn" onClick={() => navigate({ page: "inbox", id: item.id })}>Review inbox item</button>
        </li>)}</ul>}
      <div className="actions">{cursor && <button className="btn" onClick={() => setCursor(undefined)}>First page</button>}
        {page.data?.next_cursor && <button className="btn" onClick={() => setCursor(page.data?.next_cursor ?? undefined)}>Next page</button>}</div>
    </section>
    {id && <InboxReview key={project.id + id} api={api} project={project} navigate={navigate} id={id}
      item={page.data?.items.find((entry) => entry.id === id)} reloadInbox={page.refresh} />}
  </div>;
}
function InboxReview({ api, project, navigate, id, item, reloadInbox }: Screen & { id: string; item?: InboxItem; reloadInbox: () => void }) {
  const suggestions = useResource(project.id + id, (signal) => api.suggestions(project.id, id, signal));
  const mutation = useMutation();
  function refresh() { reloadInbox(); suggestions.refresh(); }
  function review(value: Suggestion, decision: "accept" | "dismiss") {
    void mutation.run(decision + value.id + ":" + value.version, ({ key }) => api.decideSuggestion(project.id, value, decision, key), (receipt) => {
      if (receipt.draft_id) navigate({ page: "draft", id: receipt.draft_id });
      else refresh();
    });
  }
  return <section className="panel stack"><h2>Review inbox item</h2>
    <p>Suggestions are generated summaries of untrusted source data. Decide whether to keep an editable draft or dismiss the suggestion.</p>
    {item?.status === "NEW" && <div className="actions"><button className="btn btn-primary" disabled={mutation.busy}
      onClick={() => void mutation.run("suggest:" + item.id + ":" + item.version, () => api.suggest(project.id, item), refresh)}>Suggest draft</button></div>}
    <ErrorNotice error={mutation.error || suggestions.error} refresh={refresh} />
    {suggestions.loading && !suggestions.data ? <Loading /> : !suggestions.data?.items.length ? <Empty>No reviewed suggestions for this item.</Empty> :
      suggestions.data.items.map((value) => <article className="record stack" data-testid="inbox-suggestion" key={value.id}>
        <div><p className="provenance">Untrusted source provenance · {value.source_ref}</p><Status value={value.status} /></div>
        <p>{value.summary}</p>
        {value.status === "SUGGESTED" && <div className="actions">
          <button className="btn btn-primary" disabled={mutation.busy} onClick={() => review(value, "accept")}>Accept to draft</button>
          <button className="btn" disabled={mutation.busy} onClick={() => review(value, "dismiss")}>Dismiss suggestion</button>
        </div>}
      </article>)}
  </section>;
}

function WorkflowWarning({ state }: { state: string }) {
  if (state === "PARTIAL") return <div className="notice notice-risk">Only part of this goal was verified. A proven branch or another effect may still exist.</div>;
  if (state === "UNCERTAIN" || state === "REQUIRES_REVIEW") return <div className="notice notice-risk">An effect is unresolved or needs manual review. Do not assume it succeeded or retry it blindly.</div>;
  if (state === "CANCEL_REQUESTED" || state === "CANCELLED") return <div className="notice">Cancellation stops eligible pending work. It does not undo effects already created.</div>;
  return null;
}
type GoalTab = "Overview" | "Artifacts" | "Verification" | "Learning (L0)";
const TABS: GoalTab[] = ["Overview", "Artifacts", "Verification", "Learning (L0)"];

type GoalScreenProps = Screen & { id: string };

function GoalScreen(props: GoalScreenProps) {
  const { api, project, navigate, id } = props;
  const goal = useResource(project.id + id, (signal) => api.goal(project.id, id, signal));
  if (goal.data) return <GoalDetails {...props} goal={goal.data} goalError={goal.error} refreshGoal={goal.refresh} />;
  return <div className="screen stack">
    <Heading eyebrow="Run detail" title="Goal details" summary="Open a goal in the selected project.">
      <button className="btn" onClick={() => navigate({ page: "goals" })}>All goals</button>
    </Heading>
    <ErrorNotice error={goal.error} refresh={goal.refresh} />
    {goal.loading && <Loading />}
  </div>;
}

function GoalDetails({ api, project, navigate, id, goal, goalError, refreshGoal }: GoalScreenProps & {
  goal: Goal; goalError: unknown; refreshGoal: () => void;
}) {
  const workflow = useResource(project.id + id, (signal) => api.workflow(project.id, id, signal), 5000);
  const revisionKey = project.id + id + ":" + (workflow.data?.plan_revision ?? "initial");
  const stateKey = revisionKey + ":" + (workflow.data?.version ?? 0)
    + ":" + JSON.stringify(workflow.data?.task_states ?? {});
  const plan = useResource(revisionKey, (signal) => api.tasks(project.id, id, signal));
  const timeline = useResource(stateKey, (signal) => api.timeline(project.id, id, signal));
  const questions = useResource(stateKey, (signal) => api.questions(project.id, id, signal));
  const actions = useResource(stateKey, (signal) => api.actions(project.id, id, signal));
  const [tab, setTab] = useState<GoalTab>("Overview");
  const [cancel, setCancel] = useState(false);
  const mutation = useMutation();
  const [result, setResult] = useState("");
  const state = workflow.data?.status ?? goal.status;
  const version = workflow.data?.version;
  function refresh() { refreshGoal(); workflow.refresh(); plan.refresh(); timeline.refresh(); questions.refresh(); actions.refresh(); }
  return <div className="screen stack">
    <Heading eyebrow="Run detail" title={goal.target ?? "Goal details"} summary="Follow authorized work, separate owner decisions, verified evidence, and any unresolved effects.">
      <button className="btn" onClick={() => navigate({ page: "goals" })}>All goals</button>
    </Heading>
    <ErrorNotice error={goalError || workflow.error} refresh={refresh} />
    <p className="goal-identifier provenance">Goal ID <code>{goal.id}</code></p>
    <section className="panel status-strip" data-testid="goal-status">
        <div><p className="eyebrow">Authoritative state</p><Status value={state} />
          <p>Updated {stamp(workflow.data?.updated_at)} · version {version ?? "–"}</p>
        </div>
        <button className="btn" onClick={refresh}>Refresh from server</button>
    </section>
    {Boolean(workflow.error) && workflow.data && <div className="notice notice-risk">Last verified snapshot is shown. Live refresh did not succeed.</div>}
    {state && <WorkflowWarning state={state} />}
    {result && <div className="notice" role="status">{result}</div>}
    {state && version !== undefined && !CLOSED.has(state) && state !== "CANCEL_REQUESTED" && <section className="panel stack">
      {cancel ? <><p>Request cancellation? Previously verified effects are not rolled back.</p><div className="actions">
        <button className="btn btn-danger" disabled={mutation.busy} onClick={() => void mutation.run(
          "cancel:" + id + ":" + version, () => api.cancel(project.id, id, version),
          () => { setCancel(false); setResult("Cancellation requested. Waiting for the server to confirm the final state."); refresh(); },
          () => { setCancel(false); refresh(); },
        )}>Confirm cancellation</button><button className="btn" disabled={mutation.busy} onClick={() => setCancel(false)}>Keep running</button>
      </div></> : <div className="actions"><button className="btn" onClick={() => setCancel(true)}>Cancel goal</button></div>}
      <ErrorNotice error={mutation.error} refresh={refresh} />
    </section>}
    <nav className="actions" aria-label="Goal detail sections">{TABS.map((name) => <button key={name} className={"btn" + (name === tab ? " btn-primary" : "")}
      aria-pressed={name === tab} onClick={() => setTab(name)}>{name}</button>)}</nav>
      {tab === "Overview" && <>
        <section className="panel decision-lane stack"><p className="eyebrow">Owner input before progress</p><h2>Questions</h2>
          <ErrorNotice error={questions.error} refresh={questions.refresh} />
          {questions.loading && !questions.data ? <Loading /> : !questions.data?.items.length ? <Empty>No questions recorded for this goal.</Empty> :
            <ul className="data-list">{questions.data.items.map((question) => <li className="record" key={question.question_id}>
              <div><strong>{questionTitle(question)}</strong><p>Deadline {stamp(question.expires_at)}</p></div><Status value={question.state} />
              <button className="btn" onClick={() => navigate({ page: "question", id: question.question_id })}>Open question</button>
            </li>)}</ul>}
        </section>
        <section className="panel stack"><h2>Approvals</h2><p>Owner decision and executor outcome are separate.</p>
          <ErrorNotice error={actions.error} refresh={actions.refresh} />
          {actions.loading && !actions.data ? <Loading /> : !actions.data?.items.length ? <Empty>No protected action proposed.</Empty> :
            <ul className="data-list">{actions.data.items.map((action) => <li className="record" key={action.action_id}>
              <div><strong>Exact-action review</strong><p className="mono">{action.action_hash}</p></div><Status value={action.state} />
              <button className="btn" onClick={() => navigate({ page: "approval", id: action.action_id })}>Review approval</button>
            </li>)}</ul>}
        </section>
        <section className="panel stack"><h2>Plan and task timeline</h2>
          <ErrorNotice error={plan.error || timeline.error} refresh={() => { plan.refresh(); timeline.refresh(); }} />
          <p>Active plan revision {plan.data?.plan_revision ?? "–"}</p>
          {plan.data?.plan_hash && <code>{plan.data.plan_hash}</code>}
          {plan.loading && !plan.data ? <Loading /> : plan.data?.items.length ? <ul className="data-list">{plan.data.items.map((task) => {
            const actual = timeline.data?.plan_revision === plan.data?.plan_revision
              ? timeline.data?.items.find((entry) => entry.task_id === task.task_id) : undefined;
            return <li key={task.task_id} className="record"><div><strong>{human(task.task_id)}</strong>
              <p>{human(task.task_type)} · {task.required ? "Required" : "Optional"}{actual ? " · " + actual.attempt_count + " attempt(s)" : ""}</p>
              {task.depends_on.length > 0 && <p>After {task.depends_on.join(", ")}</p>}
              {actual?.last_attempt_at && <p>Last attempt {stamp(actual.last_attempt_at)}</p>}</div>{actual && <Status value={actual.status} />}</li>;
          })}</ul> : <Empty>No validated plan yet.</Empty>}
        </section>
      </>}
      {tab === "Artifacts" && <ArtifactPanel api={api} project={project} goal={id} />}
      {tab === "Verification" && <VerificationPanel api={api} project={project} navigate={navigate} goal={id} />}
      {tab === "Learning (L0)" && <LearningPanel api={api} project={project} goal={id} />}
  </div>;
}
function ArtifactPanel({ api, project, goal }: { api: OwnerApi; project: Project; goal: string }) {
  const refs = useResource(project.id + goal, (signal) => api.artifacts(project.id, goal, signal));
  const [selected, setSelected] = useState<string>();
  return <section className="panel stack"><h2>Artifacts</h2><p>Scoped references linked to this goal. Verified text is never rendered as HTML.</p>
    <ErrorNotice error={refs.error} refresh={refs.refresh} />
    {refs.loading && !refs.data ? <Loading /> : !refs.data?.length ? <Empty>No accessible artifacts for this goal.</Empty> :
      <ul className="data-list">{refs.data.map((id) => <li className="record" key={id}>
        <code>{id}</code><button className="btn" onClick={() => setSelected(id)}>Inspect artifact</button></li>)}</ul>}
    {selected && <ArtifactPreview key={selected} api={api} project={project} id={selected} />}
  </section>;
}
function ArtifactPreview({ api, project, id }: { api: OwnerApi; project: Project; id: string }) {
  const metadata = useResource(project.id + id, (signal) => api.artifact(project.id, id, signal));
  const mutation = useMutation();
  const [content, setContent] = useState<{ proof: string; text: string }>();
  const snapshot = metadata.data;
  const proof = snapshot ? [project.id, snapshot.artifact_id, snapshot.revision, snapshot.sha256].join(":") : null;
  useEffect(() => {
    // A previously verified download is not authority to preview bytes after metadata changes.
    if (metadata.error || mutation.error) setContent(undefined);
  }, [metadata.error, mutation.error]);
  return <article className="panel stack" data-testid="artifact-preview"><h3>Artifact preview</h3>
    <ErrorNotice error={metadata.error || mutation.error} refresh={metadata.refresh} />
    {metadata.loading && !snapshot && <Loading />}
    {snapshot && <><dl className="meta-grid">
      <div><dt>SHA-256</dt><dd><code>{snapshot.sha256}</code></dd></div>
      <div><dt>Size and type</dt><dd>{snapshot.size_bytes} bytes · {snapshot.content_type}</dd></div>
      <div><dt>Retained until</dt><dd>{stamp(snapshot.retained_until)}</dd></div></dl>
      <div className="actions"><button className="btn" disabled={mutation.busy || metadata.loading || Boolean(metadata.error)} onClick={() => {
        if (!proof) return;
        setContent(undefined);
        void mutation.run("preview:" + proof, () => api.artifactText(project.id, snapshot), text => setContent({ proof, text }));
      }}>View verified text</button></div></>}
    {content && content.proof === proof && !metadata.loading && !metadata.error && !mutation.error &&
      <pre className="artifact-code">{content.text}</pre>}
  </article>;
}
function VerificationPanel({ api, project, navigate, goal }: Screen & { goal: string }) {
  const info = useResource(project.id + goal, (signal) => api.verification(project.id, goal, signal));
  return <section className="panel stack" data-testid="verification"><h2>Verification</h2>
    <p>Only independent verified outcomes and receipts are recorded here.</p>
    <ErrorNotice error={info.error} refresh={info.refresh} />
    {info.loading && !info.data ? <Loading /> : <>
      {!info.data?.outcomes.length ? <Empty>No verified outcomes yet.</Empty> :
        <ul className="data-list">{info.data.outcomes.map((outcome) => <li className="record" key={outcome.outcome_id}>
          <div><strong>{human(outcome.task_id)}</strong><p>{stamp(outcome.verified_at)}{outcome.reused_artifact ? " · Evidence reused" : ""}</p></div>
          <Status value={outcome.label.toUpperCase()} />
        </li>)}</ul>}
      <h3>Verified action receipts</h3>{!info.data?.receipts.length ? <Empty>No verified publication receipt.</Empty> :
        <ul className="data-list">{info.data.receipts.map((receipt) => <li className="record" key={receipt.action_id}>
          <div><strong>{receipt.operation}</strong><p className="mono">{receipt.receipt_digest}</p></div>
          <button className="btn" onClick={() => navigate({ page: "approval", id: receipt.action_id })}>Open receipt</button>
        </li>)}</ul>}
    </>}
  </section>;
}
function LearningPanel({ api, project, goal }: { api: OwnerApi; project: Project; goal: string }) {
  const info = useResource(project.id + goal, (signal) => api.learning(project.id, goal, signal));
  return <section className="panel stack" data-testid="learning"><h2>Learning (L0)</h2>
    <p>Shadow diagnostics only, visible after verified execution. These observations never change a plan, action, or permission.</p>
    <ErrorNotice error={info.error} refresh={info.refresh} />
    {info.loading && !info.data ? <Loading /> : !info.data?.observations.length ? <Empty>No linked learning observations yet.</Empty> :
      <ul className="data-list">{info.data.observations.map((entry) => <li className="record" key={entry.context_id}>
        <div><strong>{human(entry.actual_strategy_id)}</strong><p>Actual outcome: {human(entry.actual_label)} · {human(entry.timing)}
          {entry.prospective_eligible ? " · Eligible diagnostic" : " · Not prospective evidence"}</p>
          {entry.advice?.learner_version && <p>Shadow version: <code>{entry.advice.learner_version}</code></p>}</div><Status value={entry.status} />
      </li>)}</ul>}
  </section>;
}
function useDeadline(expires?: string) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!expires) return;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [expires]);
  const deadline = expires ? Date.parse(expires) : NaN;
  return !Number.isFinite(deadline) || deadline <= now;
}
const QUESTION_TITLES: Record<string, string> = {
  confirm_fixture_scope: "Confirm the committed fixture scope",
  clarify_fixture_scope: "Clarify the committed draft",
  review_fixture_evidence: "Review the verification evidence",
};
function questionTitle(question: Question) { return QUESTION_TITLES[question.question_text_ref] ?? "Owner decision requested"; }
function QuestionScreen({ api, project, navigate, id }: Screen & { id: string }) {
  const info = useResource(project.id + id, (signal) => api.question(project.id, id, signal));
  const mutation = useMutation();
  const [choice, setChoice] = useState("");
  const [notice, setNotice] = useState("");
  const question = info.data;
  const expired = useDeadline(question?.expires_at);
  function decide(decline: boolean) {
    if (!question || question.state !== "OPEN" || expired || (!decline && question.kind !== "clarification" && !question.choice_ids.includes(choice))) return;
    const reply: QuestionReply = decline ? { kind: "decline" }
      : question.kind === "clarification" ? { kind: "reaffirm" } : { kind: "choice", choice };
    const scope = "question:" + question.question_id + ":" + question.version + ":" + JSON.stringify(reply);
    setNotice("");
    void mutation.run(scope, ({ key }) => api.answer(project.id, id, question, reply, key), receipt => {
      setNotice(receipt.state === "ANSWERED" ? "Answer recorded. It does not approve a protected action." : "Question declined.");
      info.refresh();
    }, error => {
      if (error instanceof ApiError && ([409, 410].includes(error.status) || error.code === "QUESTION_ANSWER_UNCONFIRMED")) info.refresh();
    }, error => error.code === "QUESTION_ANSWER_UNCONFIRMED");
  }
  return <div className="screen stack" data-testid="question-review">
    <Heading eyebrow="Owner question · not approval" title={question ? questionTitle(question) : "Owner question"}
      summary="A question can resolve intent only within the committed scope. It cannot authorize an external action." />
    <ErrorNotice error={info.error || mutation.error} refresh={info.refresh} />
    {info.loading && !question && <Loading />}
    {notice && <div className="notice" role="status">{notice}</div>}
    {question && <section className="panel stack">
      <div className="section-title"><h2>Question review</h2><Status value={expired && question.state === "OPEN" ? "EXPIRED" : question.state} /></div>
      <dl className="meta-grid"><div><dt>Decision digest</dt><dd><code>{question.decision_digest}</code></dd></div>
        <div><dt>Question reference</dt><dd><code>{question.question_text_ref}</code></dd></div>
        <div><dt>Version</dt><dd>{question.version}</dd></div><div><dt>Deadline</dt><dd>{stamp(question.expires_at)}</dd></div></dl>
      {question.state === "OPEN" && !expired && <>
        {question.kind === "clarification" ? <p>Reaffirm the exact committed draft. No new instructions can be added here.</p> :
          <><label htmlFor="question-choice">Your choice</label><select id="question-choice" value={choice} onChange={(event) => setChoice(event.target.value)}>
            <option value="">Choose a response</option>{question.choice_ids.map((item) => <option key={item} value={item}>{human(item)}</option>)}</select></>}
        <div className="actions"><button className="btn btn-primary" disabled={mutation.busy || (question.kind !== "clarification" && !choice)}
          onClick={() => decide(false)}>Answer question</button><button className="btn" disabled={mutation.busy} onClick={() => decide(true)}>Decline question</button></div>
      </>}
      <div className="actions"><button className="btn" onClick={info.refresh}>Refresh from server</button>
        <button className="btn" onClick={() => navigate({ page: "goal", id: question.goal_id })}>Back to goal</button></div>
    </section>}
  </div>;
}
const ACTION_TITLE: Record<ActionPayload["operation"], string> = {
  "fake_publish": "Synthetic publication",
  "github.publish_branch": "Synthetic Git branch",
  "github.create_pull_request": "Synthetic pull request",
};
function PayloadFields({ payload }: { payload: ActionPayload }) {
  if (payload.operation === "fake_publish") return <>
    <div><dt>Exact target</dt><dd><code>{payload.target_id}</code></dd></div>
    <div><dt>Artifact SHA-256</dt><dd><code>{payload.artifact_sha256}</code></dd></div>
  </>;
  return <>
    <div><dt>Repository</dt><dd><code>{payload.repository_id}</code></dd></div>
    <div><dt>Installation</dt><dd><code>{payload.installation_id}</code></dd></div>
    <div><dt>Base commit</dt><dd><code>{payload.base_sha}</code></dd></div>
    {payload.operation === "github.publish_branch" ? <>
      <div><dt>Branch</dt><dd><code>{payload.branch}</code></dd></div>
      <div><dt>Verified commit</dt><dd><code>{payload.commit_sha}</code></dd></div>
      <div><dt>Artifact SHA-256</dt><dd><code>{payload.artifact_sha256}</code></dd></div>
    </> : <>
      <div><dt>Head branch and commit</dt><dd><code>{payload.head_branch}</code><br /><code>{payload.head_sha}</code></dd></div>
      <div><dt>Base branch</dt><dd><code>{payload.base_branch}</code></dd></div>
      <div><dt>Pull request title</dt><dd>{payload.title}</dd></div>
      <div><dt>Pull request body</dt><dd><pre>{payload.body}</pre></dd></div>
    </>}
  </>;
}
function samePreview(a: ActionPreview, b: ActionPreview) {
  return a.action.action_id === b.action.action_id && a.action.project_id === b.action.project_id
    && a.action.actor_scope_id === b.action.actor_scope_id && a.action_hash === b.action_hash && a.version === b.version
    && a.state === b.state && a.policy_version === b.policy_version && a.expires_at === b.expires_at
    && a.outcome === b.outcome;
}
function ApprovalScreen({ api, project, navigate, id }: Screen & { id: string }) {
  const info = useResource(project.id + id, (signal) => api.action(project.id, id, signal));
  const receipt = useResource(project.id + id, (signal) => api.actionReceipt(project.id, id, signal), 7000);
  const preview = info.error ? undefined : info.data;
  const receiptMismatch = preview && receipt.data && receipt.data.action_hash !== preview.action_hash;
  const execution = preview && !receipt.error && !receiptMismatch ? receipt.data : undefined;
  const receiptError = receipt.error || (receiptMismatch ? new ApiError(502, "ACTION_RECEIPT_UNVERIFIED") : undefined);
  const expired = useDeadline(preview?.expires_at);
  const mutation = useMutation();
  const [deciding, setDeciding] = useState<ActionDecision>();
  const [notice, setNotice] = useState("");
  function refresh() { setDeciding(undefined); info.refresh(); receipt.refresh(); }
  function commitDecision() {
    if (!preview || !deciding || expired) return;
    const decision = deciding;
    void mutation.run(decision + ":" + preview.action_hash + ":" + preview.version, async ({ key, ownerEvent }) => {
      const [fresh, owner] = await Promise.all([api.action(project.id, id), api.me()]);
      if (!samePreview(preview, fresh) || Date.parse(fresh.expires_at) <= Date.now()
        || owner.actor_id !== fresh.action.actor_scope_id || fresh.action.project_id !== project.id) {
        throw new ApiError(409, "ACTION_SCOPE_CHANGED");
      }
      return api.decideAction(project.id, preview, decision, key, ownerEvent);
    }, (decisionReceipt) => {
      setNotice("Owner decision: " + human(decisionReceipt.state) + ". This does not prove that an external effect occurred.");
      refresh();
    }, (error) => {
      if (error instanceof ApiError && ([0, 409, 410].includes(error.status)
        || error.code === "ACTION_PREVIEW_UNVERIFIED" || error.code === "ACTION_DECISION_UNCONFIRMED")) refresh();
    }, (error) => error.code === "ACTION_DECISION_UNCONFIRMED");
  }
  const selectable = preview && !expired && preview.state === "NEEDS_APPROVAL" && preview.outcome === "NEEDS_APPROVAL";
  const revocable = preview && !expired && preview.state === "APPROVED" && execution && execution.state !== "SUCCEEDED";
  return <div className="screen stack" data-testid="action-review">
    <Heading eyebrow="Protected action · exact authorization" title={preview ? ACTION_TITLE[preview.action.payload.operation] : "Approval review"}
      summary="Authorize only this immutable action. Approval does not equal execution or verified success." />
    <ErrorNotice error={info.error || mutation.error} refresh={refresh} />
    {info.loading && !preview && <Loading />}
    {notice && <div className="notice" role="status">{notice}</div>}
    {preview && <section className="panel stack">
      <div className="section-title"><h2>Exact action preview</h2><Status value={expired && preview.state === "NEEDS_APPROVAL" ? "EXPIRED" : preview.state} /></div>
      <dl className="meta-grid">
        <div><dt>Operation</dt><dd><code>{preview.action.payload.operation}</code></dd></div>
        <div><dt>Action hash</dt><dd><code>{preview.action_hash}</code></dd></div>
        <div><dt>Expires</dt><dd title={preview.expires_at}>{stamp(preview.expires_at)}</dd></div>
        <div><dt>Policy decision</dt><dd>{human(preview.outcome)} · {human(preview.reason)}</dd></div>
        <div><dt>Versions</dt><dd>Plan {preview.action.plan_revision} · policy {preview.policy_version ?? "–"} · action {preview.version}</dd></div>
        <div><dt>Scoped project</dt><dd>{project.name}</dd></div>
        <PayloadFields payload={preview.action.payload} />
      </dl>
      <div className="notice notice-risk">Only this synthetic action may proceed. Declining, revoking, or cancelling does not delete an effect already created. A branch and a pull request require separate approval.</div>
      {!deciding && <div className="actions">{selectable && <>
        <button className="btn btn-primary" onClick={() => { mutation.clear(); setDeciding("approve"); }}>Approve exact action</button>
        <button className="btn" onClick={() => { mutation.clear(); setDeciding("decline"); }}>Decline exact action</button>
      </>}{revocable && <button className="btn btn-danger" onClick={() => { mutation.clear(); setDeciding("revoke"); }}>Revoke approval</button>}
        <button className="btn" onClick={refresh}>Refresh from server</button>
        <button className="btn" onClick={() => navigate({ page: "goal", id: preview.action.goal_id })}>Back to goal</button></div>}
      {deciding && <div className="notice"><p>Confirm <strong>{deciding}</strong> for this exact hash:</p><code>{preview.action_hash}</code>
        <div className="actions"><button className="btn btn-primary" disabled={mutation.busy || expired} onClick={commitDecision}>Confirm decision</button>
          <button className="btn" disabled={mutation.busy} onClick={() => setDeciding(undefined)}>Back to review</button></div></div>}
    </section>}
    <section className="panel stack"><h2>Execution receipt</h2>
      <ErrorNotice error={receiptError} refresh={refresh} />
      {receipt.loading && !execution ? <Loading /> : execution && <>
        <Status value={execution.state} />
        {execution.receipt_digest && <p>Receipt digest <code>{execution.receipt_digest}</code></p>}
        {["UNKNOWN", "RECONCILING", "MANUAL_REVIEW"].includes(execution.state) &&
          <div className="notice notice-risk">The effect is unresolved. Do not infer success, failure, or rollback from this state.</div>}
      </>}
    </section>
  </div>;
}
function Settings({ api, project }: Screen) {
  const [cursor, setCursor] = useState<string>();
  const log = useResource(project.id + (cursor ?? ""), (signal) => api.audit(project.id, cursor, signal));
  return <div className="screen stack"><Heading eyebrow="Owner controls" title="Settings and audit" summary="Inspect scoped activity. No service credentials or raw workflow traces are exposed." />
    <section className="panel stack"><h2>Project settings</h2><p>{project.name} · Local synthetic fixture</p>
      <p>Learning is L0 observation only. No controls on this screen promote a model or change permissions.</p></section>
    <section className="panel stack"><h2>Audit trail</h2><ErrorNotice error={log.error} refresh={log.refresh} />
      {log.loading && !log.data ? <Loading /> : !log.data?.items.length ? <Empty>No scoped audit events are available.</Empty> :
        <ul className="data-list">{log.data.items.map((item) => <li className="record" key={item.id}>
          <div><strong>{human(item.event)}</strong><p>{stamp(item.occurred_at)}</p></div><span>{human(item.result)}</span>
        </li>)}</ul>}
      <div className="actions">{cursor && <button className="btn" onClick={() => setCursor(undefined)}>First page</button>}
        {log.data?.next_cursor && <button className="btn" onClick={() => setCursor(log.data?.next_cursor ?? undefined)}>Next page</button>}</div>
    </section></div>;
}

export function OwnerScreens({ api, route, project, navigate }: OwnerScreenProps) {
  const props = { api, project, navigate };
  switch (route.page) {
    case "desk": return <Desk key={project.id} {...props} />;
    case "goals": return <Goals key={project.id} {...props} />;
    case "draft": return route.id ? <EditDraft key={project.id + route.id} id={route.id} {...props} /> : <NewDraft key={project.id} {...props} />;
    case "inbox": return <Inbox key={project.id} id={route.id} {...props} />;
    case "goal": return <GoalScreen key={project.id + route.id} id={route.id} {...props} />;
    case "question": return <QuestionScreen key={project.id + route.id} id={route.id} {...props} />;
    case "approval": return <ApprovalScreen key={project.id + route.id} id={route.id} {...props} />;
    case "settings": return <Settings key={project.id} {...props} />;
    case "notifications": return null;
  }
}
