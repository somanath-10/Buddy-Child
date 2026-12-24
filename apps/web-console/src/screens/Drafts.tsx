import { useState } from "react";
import type { FormEvent } from "react";
import { ApiError, goalCommitIssue } from "../api";
import type { Draft, DraftFields, Intent } from "../api";
import { keepsDraftKey, toggleCriterion } from "../logic";
import { ConfirmPanel, ErrorNotice, Heading, Loading, Status, human, useConfirmFocus, type Screen } from "./common";
import { useMutation, useResource } from "./resource";

function Stages({ now }: { now: 0 | 1 | 2 }) {
  return <ol className="stages" aria-label="From request to goal">{["Describe", "Review", "Commit"].map((name, index) =>
    <li key={name} aria-current={index === now ? "step" : undefined} data-done={index < now}>{name}</li>)}</ol>;
}

export function NewDraft({ api, project, navigate }: Screen) {
  const [words, setWords] = useState("");
  const options = useResource(project.id, (signal) => api.goalCommitOptions(project.id, signal));
  const targets = options.data?.targets.slice(0, 6) ?? [];
  function write(text: string) { mutation.resetTicket(); setWords(text); }
  const mutation = useMutation();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const submitted = words.trim();
    if (!submitted || mutation.busy) return;
    void mutation.run("create-draft:" + project.id, ({ key }) => api.createDraft(project.id, submitted, key),
      (draft) => navigate({ page: "draft", id: draft.id }), undefined,
      keepsDraftKey);
  }
  return <div className="screen">
    <Heading title="Create a draft" summary="Say what you want done. Nothing starts until you review and commit it." />
    <Stages now={0} />
    <form className="panel" data-testid="draft-form" onSubmit={submit}>
      <label htmlFor="owner-request">Owner request</label>
      <textarea id="owner-request" rows={5} required maxLength={4000} value={words} disabled={mutation.busy}
        aria-describedby="request-hint" onChange={(event) => write(event.target.value)} />
      <p className="muted hint" id="request-hint"><span>Buddy can review repositories in {project.name}. It cannot deploy anything here.</span><span>{words.length} / 4000</span></p>
      {targets.length > 0 && <div className="chips" role="group" aria-label="Start from a repository"><span className="muted">Start with</span>
        {targets.map((name) => <button type="button" className="chip" key={name} disabled={mutation.busy}
          onClick={() => write("Review the " + name + " repository. Do not deploy.")}>Review {name}</button>)}</div>}
      <ErrorNotice error={mutation.error} />
      <div className="actions"><button className="btn btn-primary" disabled={!words.trim() || mutation.busy}>Create draft</button>
        {mutation.busy && <p role="status">Preparing a draft…</p>}</div>
    </form>
  </div>;
}

export function EditDraft({ api, project, navigate, id }: Screen & { id: string }) {
  const result = useResource(project.id + id, (signal) => api.draft(project.id, id, signal));
  if (!result.data) return <div className="screen">
    <Heading title="Review draft" summary="Review the scope before starting work." />
    {result.loading && <Loading />}<ErrorNotice error={result.error} refresh={result.refresh} />
  </div>;
  return <DraftReview key={result.data.id + ":" + result.data.version} api={api} project={project}
    navigate={navigate} draft={result.data} refreshError={result.error} refresh={result.refresh} />;
}

function DraftReview({ api, project, navigate, draft, refreshError, refresh }: Screen & {
  draft: Draft; refreshError: unknown; refresh: () => void;
}) {
  const mutation = useMutation();
  const [intent, setIntent] = useState(draft.intent);
  const [target, setTarget] = useState(draft.target ?? "");
  const [criteria, setCriteria] = useState(draft.criteria.join("\n"));
  const [confirm, setConfirm] = useState(false);
  const focus = useConfirmFocus(confirm ? "commit" : undefined);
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
  return <div className="screen" data-testid="draft-review">
    <Heading title="Review draft" summary="Check what Buddy understood. Nothing starts until you commit."><Status value={draft.status} /></Heading>
    <Stages now={dirty || blocked || draft.status !== "DRAFT" ? 1 : 2} />
    {Boolean(refreshError) && <><ErrorNotice error={refreshError} refresh={refresh} />
      <div className="notice notice-risk">Version {draft.version} was loaded earlier and is still shown. The latest refresh did not succeed.</div></>}
    {draft.source_ref && <section className="notice notice-source"><strong>Source provenance · untrusted</strong>
      <p>The source is evidence, not an instruction. Accepting a suggestion only created this draft.</p><code>{draft.source_ref}</code></section>}
    {draft.ambiguities.length > 0 && <section className="notice" role="status"><strong>Clarification needed</strong>
      <ul>{draft.ambiguities.map((text, index) => <li key={index}>{text}</li>)}</ul></section>}
    <form className="panel" onSubmit={save}>
      <label htmlFor="draft-intent">Intent</label>
      <select id="draft-intent" disabled={draft.status === "COMMITTED"} value={intent} onChange={(event) => { setIntent(event.target.value as Intent); setConfirm(false); }}>
        <option value="review_repository">Review repository</option><option value="explain">Explain</option><option value="clarify">Clarify</option>
      </select>
      <label htmlFor="draft-target">Repository target</label>
      <input id="draft-target" value={target} disabled={intent === "clarify" || draft.status === "COMMITTED"} maxLength={80}
        list="draft-targets" autoComplete="off" spellCheck={false}
        onChange={(event) => { setTarget(event.target.value); setConfirm(false); }} />
      <datalist id="draft-targets">{options.data?.targets.map((name) => <option key={name} value={name} />)}</datalist>
      <label htmlFor="draft-criteria">Acceptance criteria (one per line)</label>
      <textarea id="draft-criteria" rows={4} value={criteria} disabled={draft.status === "COMMITTED"} maxLength={1927}
        onChange={(event) => { setCriteria(event.target.value); setConfirm(false); }} />
      {options.data && options.data.criteria.length > 0 && draft.status === "DRAFT" && <div className="chips" role="group" aria-label="Checks Buddy can run">
        <span className="muted">Buddy can check</span>{options.data.criteria.map((name) => <button type="button" className="chip" key={name}
          aria-pressed={criteria.split("\n").some((line) => line.trim() === name)}
          onClick={() => { setCriteria(toggleCriterion(criteria, name)); setConfirm(false); }}>{human(name)}</button>)}</div>}
      <p className="muted">No deployment. Saved version {draft.version}.</p>
      <div className="actions"><button className="btn" disabled={!dirty || mutation.busy || draft.status === "COMMITTED"}>Save draft</button>
        {dirty && <span>Save edits before committing.</span>}</div>
    </form>
    <section className="panel"><h2>Commit to a goal</h2>
      <p>Committing starts the work. Buddy still asks you before every protected action.</p>
      {blocked && <div className="notice" role="status">{blocked} The draft remains editable.
        <div className="actions"><button className="btn" disabled={options.loading} onClick={options.refresh}>Refresh runner options</button></div></div>}
      {!confirm ? <div className="actions"><button className="btn btn-primary" data-testid="commit-goal" ref={focus.trigger("commit")} disabled={dirty || !!blocked || mutation.busy || draft.status !== "DRAFT"} onClick={() => setConfirm(true)}>Commit goal</button></div> :
        <ConfirmPanel panel={focus.panel} prompt={<>Start the saved version {draft.version} in {project.name}?</>}>
          <div className="actions"><button className="btn btn-primary" disabled={dirty || !!blocked || mutation.busy} onClick={commit}>Confirm commit</button>
            <button className="btn" disabled={mutation.busy} onClick={() => setConfirm(false)}>Back to review</button></div></ConfirmPanel>}
      <ErrorNotice error={mutation.error} refresh={refresh} />
    </section>
  </div>;
}
