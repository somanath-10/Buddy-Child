import { useState } from "react";
import { ErrorNotice, Heading, Listing, human, stamp, type Screen } from "./common";
import { useResource } from "./resource";

export function Settings({ api, project }: Screen) {
  const [cursor, setCursor] = useState<string>();
  const log = useResource(project.id + (cursor ?? ""), (signal) => api.audit(project.id, cursor, signal));
  return <div className="screen stack"><Heading eyebrow="Owner controls" title="Settings and audit" summary="Inspect scoped activity. No service credentials or raw workflow traces are exposed." />
    <section className="panel stack"><h2>Project settings</h2><p>{project.name} · Local synthetic fixture</p>
      <p>Learning is L0 observation only. No controls on this screen promote a model or change permissions.</p></section>
    <section className="panel stack"><h2>Audit trail</h2><ErrorNotice error={log.error} refresh={log.refresh} />
      <Listing resource={log} items={(data) => data.items} empty="No scoped audit events are available.">
        {(data) => <ul className="data-list">{data.items.map((item) => <li className="record" key={item.id}>
          <div><strong>{human(item.event)}</strong><p>{stamp(item.occurred_at)}</p></div><span>{human(item.result)}</span>
        </li>)}</ul>}</Listing>
      <div className="actions">{cursor && <button className="btn" onClick={() => setCursor(undefined)}>First page</button>}
        {log.data?.next_cursor && <button className="btn" onClick={() => setCursor(log.data?.next_cursor ?? undefined)}>Next page</button>}</div>
    </section></div>;
}
