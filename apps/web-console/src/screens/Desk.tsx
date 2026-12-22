import type { Notification, Page } from "../api";
import type { Navigate, OwnerRoute } from "../navigation";
import { ErrorNotice, Heading, Listing, human, stamp, type Screen } from "./common";
import { GoalCards, NO_GOALS } from "./Goals";
import { useResource } from "./resource";

function ItemRoute({ item, navigate }: { item: Notification; navigate: Navigate }) {
  // A notification can navigate only to an authoritative scoped resource. It does not decide anything.
  const kind = item.subject_kind.toLowerCase();
  const route: OwnerRoute = kind === "question" || kind === "owner_question"
    ? { page: "question", id: item.subject_ref }
    : kind === "approval" || kind === "action" || kind === "action_approval"
      ? { page: "approval", id: item.subject_ref } : { page: "goal", id: item.goal_id };
  return <button className="btn" onClick={() => navigate(route)}>Open review</button>;
}

export function Desk({ api, project, navigate }: Screen) {
  const recent = useResource(project.id, (signal) => api.goals(project.id, undefined, signal));
  const attention = useResource(project.id, (signal) => api.notifications(project.id, undefined, signal), { poll: 10000 });
  // Marking a notification read never resolves the decision referenced by it.
  const waiting = (kind: Notification["subject_kind"]) => (page: Page<Notification>) => page.items.filter((item) =>
    item.subject_kind === kind && !["COMPLETED", "FAILED", "DENIED", "CANCELLED", "PARTIAL"].includes(item.goal_status));
  const group = (kind: Notification["subject_kind"], blank: string) => <Listing resource={attention} items={waiting(kind)} empty={blank}>
    {(page) => <ul className="data-list">{waiting(kind)(page).map((item) => <li className="record" key={item.notification_id}>
      <div><strong>{human(item.template_id)}</strong><p>{stamp(item.created_at)}</p></div><ItemRoute item={item} navigate={navigate} />
    </li>)}</ul>}</Listing>;
  return <div className="screen stack">
    <Heading eyebrow="Owner workspace" title="Signal Desk" summary="Turn a request into a reviewed goal. Keep every decision and every verified effect in view.">
      <button className="btn btn-primary" onClick={() => navigate({ page: "draft" })}>New draft</button>
    </Heading>
    <div className="notice">Local fixture environment. External writes, voice delivery, and learning authority are not enabled here.</div>
    <ErrorNotice error={attention.error} refresh={attention.refresh} />
    <section className="panel decision-lane"><p className="eyebrow">Priority 01 · owner input</p><h2>Questions</h2>
      <p>Open a recorded prompt to load current state. Reading a notification does not answer it.</p>{group("owner_question", "No recent question prompts for active goals.")}
    </section>
    <section className="panel"><p className="eyebrow">Priority 02 · exact decisions</p><h2>Approvals</h2>
      <p>Open the immutable action preview before deciding.</p>{group("action_approval", "No recent approval prompts for active goals.")}
    </section>
    <section className="panel"><h2>Recent goals</h2><ErrorNotice error={recent.error} refresh={recent.refresh} />
      <Listing resource={recent} items={(page) => page.items} empty={NO_GOALS}>
        {(page) => <GoalCards list={page.items.slice(0, 6)} navigate={navigate} />}</Listing></section>
  </div>;
}
