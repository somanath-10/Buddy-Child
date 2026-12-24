import type { Notification } from "../api";
import { goalGroup, type Prompt } from "../logic";
import type { Navigate } from "../navigation";
import { actionTitle } from "./Approval";
import type { Attention } from "./attention";
import { Empty, ErrorNotice, Heading, Listing, Loading, Time, TimeLeft, type Screen } from "./common";
import { GoalCards, NO_GOALS } from "./Goals";
import { questionTitle } from "./Question";
import { useResource } from "./resource";

function PromptRow({ prompt: { item, question, action }, target, navigate }: { prompt: Prompt; target?: string | null; navigate: Navigate }) {
  // A prompt can navigate only to an authoritative scoped resource. It does not decide anything.
  const asked = item.subject_kind === "owner_question";
  const expires = (question ?? action)?.expires_at;
  return <li className="row">
    <div><strong>{question ? questionTitle(question) : action ? actionTitle(action.action.payload)
      : asked ? "Buddy needs an answer" : "Protected action needs review"}</strong>
      <p>{target && <>{target} · </>}asked <Time value={item.created_at} />{expires && <> · <TimeLeft expires={expires} /></>}</p></div>
    <button className="btn btn-primary" onClick={() => navigate({ page: asked ? "question" : "approval", id: item.subject_ref })}>Open review</button>
  </li>;
}

export function Desk({ api, project, navigate, attention }: Screen & { attention: Attention }) {
  const recent = useResource(project.id, (signal) => api.goals(project.id, undefined, signal), { poll: 60_000 });
  const goals = recent.data?.items ?? [];
  const waiting = attention.prompts.length;
  const lane = (kind: Notification["subject_kind"], blank: string) => {
    const prompts = attention.prompts.filter(({ item }) => item.subject_kind === kind);
    if (!attention.loaded) return attention.loading ? <Loading /> : <Empty>This list could not be loaded.</Empty>;
    return prompts.length ? <ul className="rows">{prompts.map((prompt) => <PromptRow key={prompt.item.subject_ref} prompt={prompt}
      target={goals.find((goal) => goal.id === prompt.item.goal_id)?.target} navigate={navigate} />)}</ul> : <Empty>{blank}</Empty>;
  };
  const group = (name: "active" | "check" | "done") => goals.filter((goal) => goalGroup(goal.status) === name);
  return <div className="screen">
    <Heading title={!attention.loaded ? "Your desk" : waiting ? waiting + (waiting === 1 ? " decision is" : " decisions are") + " waiting for you" : "Nothing is waiting for you"}
      summary={waiting ? "Buddy is paused on these until you decide." : "Buddy will list questions and approvals here when it needs you."}>
      <button className="btn btn-primary" onClick={() => navigate({ page: "draft" })}>New draft</button>
    </Heading>
    <ErrorNotice error={attention.error} refresh={attention.refresh} />
    <div className="split">
      <section className="panel"><h2>Questions</h2>{lane("owner_question", "No open questions.")}</section>
      <section className="panel"><h2>Approvals</h2>{lane("action_approval", "No actions to approve.")}</section>
    </div>
    <ErrorNotice error={recent.error} refresh={recent.refresh} />
    {group("check").length > 0 && <section className="panel"><h2>Check these results</h2>
      <p className="muted">Buddy could not fully verify what happened here.</p>
      <GoalCards list={group("check")} navigate={navigate} /></section>}
    <section className="panel"><h2>In progress</h2>
      <Listing resource={recent} items={() => group("active")} empty={goals.length ? "No goals are running." : NO_GOALS}>
        {() => <GoalCards list={group("active")} navigate={navigate} />}</Listing></section>
    {group("done").length > 0 && <section className="panel"><div className="section-title"><h2>Recently finished</h2>
      <button className="btn btn-quiet" onClick={() => navigate({ page: "goals" })}>All goals</button></div>
      <GoalCards list={group("done").slice(0, 5)} navigate={navigate} /></section>}
  </div>;
}
