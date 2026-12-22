import { useState } from "react";
import type { FormEvent } from "react";
import type { Goal } from "../api";
import { routeHref, type Navigate } from "../navigation";
import { ErrorNotice, Heading, Listing, Status, human, stamp, type Screen } from "./common";
import { useResource } from "./resource";

export const NO_GOALS = "No committed goals in this project.";
// Goals arrive newest first. Keep the server order: its cursors depend on it.
export function GoalCards({ list, navigate }: { list: Goal[]; navigate: Navigate }) {
  return <ul className="data-list">{list.map((goal) => <li className="record" key={goal.id}>
    <div><strong>{goal.target || human(goal.intent)}</strong><p>{stamp(goal.created_at)}</p></div><Status value={goal.status} />
    <button className="btn" onClick={() => navigate({ page: "goal", id: goal.id })}>Open goal</button>
  </li>)}</ul>;
}

export function Goals({ api, project, navigate }: Screen) {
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
        <Listing resource={page} items={() => matches}
          empty={term ? "No matches on this page. Try another page or a full goal ID." : NO_GOALS}>
          {() => <GoalCards list={matches} navigate={navigate} />}
        </Listing>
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
