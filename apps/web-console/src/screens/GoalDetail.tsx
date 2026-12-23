import { useRef, useState } from "react";
import type { Goal } from "../api";
import { workflowSettled } from "../logic";
import {
  ConfirmPanel, ErrorNotice, Heading, Listing, Loading, Status, human, stamp, useConfirmFocus, type Screen,
} from "./common";
import { ArtifactPanel, LearningPanel, VerificationPanel } from "./GoalPanels";
import { questionTitle } from "./Question";
import { useMutation, useResource } from "./resource";

const CLOSED = new Set(["COMPLETED", "FAILED", "CANCELLED", "PARTIAL", "DENIED", "REQUIRES_REVIEW"]);

function WorkflowWarning({ state }: { state: string }) {
  if (state === "PARTIAL") return <div className="notice notice-risk">Only part of this goal was verified. A proven branch or another effect may still exist.</div>;
  if (state === "UNCERTAIN" || state === "REQUIRES_REVIEW") return <div className="notice notice-risk">An effect is unresolved or needs manual review. Do not assume it succeeded or retry it blindly.</div>;
  if (state === "CANCEL_REQUESTED" || state === "CANCELLED") return <div className="notice">Cancellation stops eligible pending work. It does not undo effects already created.</div>;
  return null;
}

type GoalTab = "Overview" | "Artifacts" | "Verification" | "Learning (L0)";
const TABS: GoalTab[] = ["Overview", "Artifacts", "Verification", "Learning (L0)"];

type GoalScreenProps = Screen & { id: string };

export function GoalScreen(props: GoalScreenProps) {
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
  const workflow = useResource(project.id + id, (signal) => api.workflow(project.id, id, signal), { poll: 5000 });
  const opened = useRef(false);
  if (workflowSettled(workflow)) opened.current = true;
  const enabled = opened.current;
  const revisionKey = project.id + id + ":" + (workflow.data?.plan_revision ?? "none");
  const stateKey = revisionKey + ":" + (workflow.data?.version ?? 0)
    + ":" + JSON.stringify(workflow.data?.task_states ?? {});
  // The same goal's records are read again in place when its workflow moves, so the
  // sections keep their last data instead of flashing a loader. Another goal is a new key.
  const record = project.id + id;
  const plan = useResource(record, (signal) => api.tasks(project.id, id, signal), { enabled, epoch: revisionKey });
  const timeline = useResource(record, (signal) => api.timeline(project.id, id, signal), { enabled, epoch: stateKey });
  const questions = useResource(record, (signal) => api.questions(project.id, id, signal), { enabled, epoch: stateKey });
  const actions = useResource(record, (signal) => api.actions(project.id, id, signal), { enabled, epoch: stateKey });
  const [tab, setTab] = useState<GoalTab>("Overview");
  const [cancel, setCancel] = useState(false);
  const mutation = useMutation();
  const [result, setResult] = useState("");
  const state = workflow.data?.status ?? goal.status;
  const version = workflow.data?.version;
  // Tab records are read again in place when the workflow moves or the owner refreshes the page.
  const [refreshes, setRefreshes] = useState(0);
  const epoch = [stateKey, state, refreshes].join(":");
  const focus = useConfirmFocus(cancel ? "cancel" : undefined);
  function refresh() { setRefreshes((count) => count + 1); refreshGoal(); workflow.refresh(); plan.refresh(); timeline.refresh(); questions.refresh(); actions.refresh(); }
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
      {cancel ? <ConfirmPanel panel={focus.panel} prompt="Request cancellation? Previously verified effects are not rolled back."><div className="actions">
        <button className="btn btn-danger" disabled={mutation.busy} onClick={() => void mutation.run(
          "cancel:" + id + ":" + version, () => api.cancel(project.id, id, version),
          () => { setCancel(false); setResult("Cancellation requested. Waiting for the server to confirm the final state."); refresh(); },
          () => { setCancel(false); refresh(); },
        )}>Confirm cancellation</button><button className="btn" disabled={mutation.busy} onClick={() => setCancel(false)}>Keep running</button>
      </div></ConfirmPanel> : <div className="actions"><button className="btn" ref={focus.trigger("cancel")} onClick={() => setCancel(true)}>Cancel goal</button></div>}
      <ErrorNotice error={mutation.error} refresh={refresh} />
    </section>}
    <nav className="actions" aria-label="Goal detail sections">{TABS.map((name) => <button key={name} className={"btn" + (name === tab ? " btn-primary" : "")}
      aria-pressed={name === tab} onClick={() => setTab(name)}>{name}</button>)}</nav>
      {tab === "Overview" && <>
        <section className="panel decision-lane stack"><p className="eyebrow">Owner input before progress</p><h2>Questions</h2>
          <ErrorNotice error={questions.error} refresh={questions.refresh} />
          <Listing resource={questions} items={(data) => data.items} empty="No questions recorded for this goal.">
            {(data) => <ul className="data-list">{data.items.map((question) => <li className="record" key={question.question_id}>
              <div><strong>{questionTitle(question)}</strong><p>Deadline {stamp(question.expires_at)}</p></div><Status value={question.state} />
              <button className="btn" onClick={() => navigate({ page: "question", id: question.question_id })}>Open question</button>
            </li>)}</ul>}</Listing>
        </section>
        <section className="panel stack"><h2>Approvals</h2><p>Owner decision and executor outcome are separate.</p>
          <ErrorNotice error={actions.error} refresh={actions.refresh} />
          <Listing resource={actions} items={(data) => data.items} empty="No protected action proposed.">
            {(data) => <ul className="data-list">{data.items.map((action) => <li className="record" key={action.action_id}>
              <div><strong>Exact-action review</strong><p className="mono">{action.action_hash}</p></div><Status value={action.state} />
              <button className="btn" onClick={() => navigate({ page: "approval", id: action.action_id })}>Review approval</button>
            </li>)}</ul>}</Listing>
        </section>
        <section className="panel stack"><h2>Plan and task timeline</h2>
          <ErrorNotice error={plan.error || timeline.error} refresh={() => { plan.refresh(); timeline.refresh(); }} />
          <p>Active plan revision {plan.data?.plan_revision ?? "–"}</p>
          {plan.data?.plan_hash && <code>{plan.data.plan_hash}</code>}
          <Listing resource={plan} items={(data) => data.items} empty="No validated plan yet.">{(data) => <ul className="data-list">{data.items.map((task) => {
            const actual = timeline.data?.plan_revision === data.plan_revision
              ? timeline.data?.items.find((entry) => entry.task_id === task.task_id) : undefined;
            return <li key={task.task_id} className="record"><div><strong>{human(task.task_id)}</strong>
              <p>{human(task.task_type)} · {task.required ? "Required" : "Optional"}{actual ? " · " + actual.attempt_count + " attempt(s)" : ""}</p>
              {task.depends_on.length > 0 && <p>After {task.depends_on.join(", ")}</p>}
              {actual?.last_attempt_at && <p>Last attempt {stamp(actual.last_attempt_at)}</p>}</div>{actual && <Status value={actual.status} />}</li>;
          })}</ul>}</Listing>
        </section>
      </>}
      {tab === "Artifacts" && <ArtifactPanel api={api} project={project} goal={id} epoch={epoch} />}
      {tab === "Verification" && <VerificationPanel api={api} project={project} navigate={navigate} goal={id} epoch={epoch} />}
      {tab === "Learning (L0)" && <LearningPanel api={api} project={project} goal={id} epoch={epoch} />}
  </div>;
}
