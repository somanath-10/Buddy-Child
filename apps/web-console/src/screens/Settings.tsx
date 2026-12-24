import { useState } from "react";
import { ErrorNotice, Heading, Listing, Time, human, type Screen } from "./common";
import { useResource } from "./resource";

export function Settings({ api, project, navigate }: Screen) {
  const [cursor, setCursor] = useState<string>();
  const log = useResource(project.id + (cursor ?? ""), (signal) => api.audit(project.id, cursor, signal));
  return <div className="screen"><Heading title="Settings and audit" summary="What this console can do, and a record of what happened." />
    <section className="panel"><h2>This environment</h2><dl className="facts">
        <div><dt>Workspace</dt><dd>{project.name}</dd></div>
        <div><dt>Mode</dt><dd>Local fixture with synthetic data. No live integrations.</dd></div>
        <div><dt>Learning</dt><dd>L0, observation only. It cannot change permissions.</dd></div>
        <div><dt>Your access token</dt><dd>Kept in this tab’s memory. Reloading or signing out clears it.</dd></div></dl></section>
    <section className="panel"><h2>Audit trail</h2><ErrorNotice error={log.error} refresh={log.refresh} />
      <Listing resource={log} items={(data) => data.items} empty="No scoped audit events are available.">
        {(data) => <ul className="rows">{data.items.map((item) => <li className="row" key={item.id}>
          <div><strong>{human(item.event.replace(/\./g, " "))}</strong><p>{human(item.result)} · <Time value={item.occurred_at} /></p></div>
          <button className="btn" onClick={() => navigate({ page: "goal", id: item.goal_id })}>Open goal</button>
        </li>)}</ul>}</Listing>
      <div className="actions">{cursor && <button className="btn" onClick={() => setCursor(undefined)}>First page</button>}
        {log.data?.next_cursor && <button className="btn" onClick={() => setCursor(log.data?.next_cursor ?? undefined)}>Next page</button>}</div>
    </section></div>;
}
