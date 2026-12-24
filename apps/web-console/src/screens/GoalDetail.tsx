import { useRef, useState } from "react";
import type { Goal } from "../api";
import { goalGroup, goalSummary, planProgress, workflowSettled } from "../logic";
import {
  ConfirmPanel, CopyButton, ErrorNotice, Heading, Listing, Loading, Status, Time, TimeLeft, human, useConfirmFocus, type Screen,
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
  return <div className="screen">
    <Heading title="Goal details" summary="Open a goal in the selected project.">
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
  const progress = planProgress(plan.data, timeline.data);
  const question = questions.data?.items.find((item) => item.state === "OPEN");
  const action = actions.data?.items.find((item) => item.state === "NEEDS_APPROVAL");
  const live = goalGroup(state) === "active";
  const cancellable = version !== undefined && !CLOSED.has(state) && state !== "CANCEL_REQUESTED";
  return <div className="screen">
    <Heading title={goal.target ?? "Goal details"} summary={<>{human(goal.intent)} · started <Time value={goal.created_at} /></>}>
      <button className="btn" onClick={() => navigate({ page: "goals" })}>All goals</button>
    </Heading>
    <ErrorNotice error={goalError || workflow.error} refresh={refresh} />
    <section className="panel hero" data-testid="goal-status" data-group={goalGroup(state)}>
      <div className="section-title"><Status value={state} />
        <p className="muted">Updated <Time value={workflow.data?.updated_at} /></p></div>
      <p className="lead">{goalSummary(state)}</p>
      {progress && <div className="progress"><progress max={progress.total} value={progress.done} aria-label="Steps finished" />
        <span>{progress.done} of {progress.total} steps finished</span></div>}
      <div className="actions">
        {live && question && <button className="btn btn-primary" onClick={() => navigate({ page: "question", id: question.question_id })}>Answer now</button>}
        {live && action && <button className="btn btn-primary" onClick={() => navigate({ page: "approval", id: action.action_id })}>Review the action</button>}
        <button className="btn" onClick={refresh}>Refresh from server</button>
        {cancellable && !cancel && <button className="btn btn-danger" ref={focus.trigger("cancel")} onClick={() => setCancel(true)}>Cancel goal</button>}
      </div>
      {cancellable && cancel && <ConfirmPanel panel={focus.panel} prompt="Request cancellation? Previously verified effects are not rolled back."><div className="actions">
        <button className="btn btn-danger" disabled={mutation.busy} onClick={() => void mutation.run(
          "cancel:" + id + ":" + version, () => api.cancel(project.id, id, version),
          () => { setCancel(false); setResult("Cancellation requested. Waiting for the server to confirm the final state."); refresh(); },
          () => { setCancel(false); refresh(); },
        )}>Confirm cancellation</button><button className="btn" disabled={mutation.busy} onClick={() => setCancel(false)}>Keep running</button>
      </div></ConfirmPanel>}
      <ErrorNotice error={mutation.error} refresh={refresh} />
    </section>
    {Boolean(workflow.error) && workflow.data && <div className="notice notice-risk">Last verified snapshot is shown. Live refresh did not succeed.</div>}
    <WorkflowWarning state={state} />
    {result && <div className="notice" role="status">{result}</div>}
    <nav className="tabs" aria-label="Goal detail sections">{TABS.map((name) => <button type="button" key={name} className="tab"
      aria-pressed={name === tab} onClick={() => setTab(name)}>{name}</button>)}</nav>
      {tab === "Overview" && <div className="split split-wide">
        <section className="panel"><h2>Steps</h2>
          <ErrorNotice error={plan.error || timeline.error} refresh={() => { plan.refresh(); timeline.refresh(); }} />
          <Listing resource={plan} items={(data) => data.items} empty="No validated plan yet.">{(data) => <ol className="steps">{data.items.map((task) => {
            const actual = timeline.data?.plan_revision === data.plan_revision
              ? timeline.data?.items.find((entry) => entry.task_id === task.task_id) : undefined;
            return <li key={task.task_id} data-step={actual?.status ?? "PENDING"}><div><strong>{human(task.task_id)}</strong>
              <p>{task.required ? "Required" : "Optional"}
                {actual && actual.attempt_count > 1 ? " · " + actual.attempt_count + " attempts" : ""}
                {actual?.last_attempt_at ? <> · last run <Time value={actual.last_attempt_at} /></>
                  : task.depends_on.length > 0 ? " · after " + task.depends_on.map((name) => human(name).toLowerCase()).join(", ") : ""}</p></div>
              {actual && <Status value={actual.status} />}</li>;
          })}</ol>}</Listing>
        </section>
        <div className="screen">
        <section className="panel"><h2>Questions</h2>
          <ErrorNotice error={questions.error} refresh={questions.refresh} />
          <Listing resource={questions} items={(data) => data.items} empty="No questions for this goal.">
            {(data) => <ul className="rows">{data.items.map((item) => <li className="row" key={item.question_id}>
              <div><strong>{questionTitle(item)}</strong>{item.state === "OPEN" && <p><TimeLeft expires={item.expires_at} /></p>}</div><Status value={item.state} />
              <button className="btn" onClick={() => navigate({ page: "question", id: item.question_id })}>Open question</button>
            </li>)}</ul>}</Listing>
        </section>
        <section className="panel"><h2>Approvals</h2>
          <ErrorNotice error={actions.error} refresh={actions.refresh} />
          <Listing resource={actions} items={(data) => data.items} empty="No protected action proposed.">
            {(data) => <ul className="rows">{data.items.map((item) => <li className="row" key={item.action_id}>
              <div><strong>Protected action</strong><p>Action hash <code title={item.action_hash}>{item.action_hash.slice(0, 12)}…</code></p></div><Status value={item.state} />
              <button className="btn" onClick={() => navigate({ page: "approval", id: item.action_id })}>Review approval</button>
            </li>)}</ul>}</Listing>
        </section>
        <section className="panel"><h2>Reference</h2><dl className="facts">
          <div className="goal-identifier"><dt>Goal ID</dt><dd><code>{goal.id}</code> <CopyButton value={goal.id} name="goal ID" /></dd></div>
          <div><dt>Must be true at the end</dt><dd>{goal.criteria.map(human).join(", ") || "–"}</dd></div>
          <div><dt>Versions</dt><dd>Plan {plan.data?.plan_revision ?? "–"} · workflow {version ?? "–"}</dd></div>
          {plan.data?.plan_hash && <div><dt>Plan hash</dt><dd><code>{plan.data.plan_hash}</code></dd></div>}
        </dl></section>
        </div>
      </div>}
      {tab === "Artifacts" && <ArtifactPanel api={api} project={project} goal={id} epoch={epoch} />}
      {tab === "Verification" && <VerificationPanel api={api} project={project} navigate={navigate} goal={id} epoch={epoch} />}
      {tab === "Learning (L0)" && <LearningPanel api={api} project={project} goal={id} epoch={epoch} />}
  </div>;
}
