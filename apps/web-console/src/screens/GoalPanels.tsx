import { useEffect, useState } from "react";
import type { OwnerApi, Project } from "../api";
import { ErrorNotice, Listing, Loading, Status, Time, human, stamp, type Screen } from "./common";
import { useMutation, useResource } from "./resource";

export function ArtifactPanel({ api, project, goal, epoch }: { api: OwnerApi; project: Project; goal: string; epoch: string }) {
  const refs = useResource(project.id + goal, (signal) => api.artifacts(project.id, goal, signal), { epoch });
  const [selected, setSelected] = useState<string>();
  return <section className="panel"><h2>Artifacts</h2><p className="muted">Files recorded for this goal. Text is checked against its fingerprint before it is shown.</p>
    <ErrorNotice error={refs.error} refresh={refs.refresh} />
    <Listing resource={refs} items={(data) => data} empty="No accessible artifacts for this goal.">
      {(data) => <ul className="rows">{data.map((id) => <li className="row" key={id}>
        <code>{id}</code><button className="btn" onClick={() => setSelected(id)}>Inspect artifact</button></li>)}</ul>}</Listing>
    {selected && <ArtifactPreview key={selected} api={api} project={project} id={selected} epoch={epoch} />}
  </section>;
}
function ArtifactPreview({ api, project, id, epoch }: { api: OwnerApi; project: Project; id: string; epoch: string }) {
  const metadata = useResource(project.id + id, (signal) => api.artifact(project.id, id, signal), { epoch });
  const mutation = useMutation();
  const [content, setContent] = useState<{ proof: string; text: string }>();
  const snapshot = metadata.data;
  const proof = snapshot ? [project.id, snapshot.artifact_id, snapshot.revision, snapshot.sha256].join(":") : null;
  useEffect(() => {
    // A previously verified download is not authority to preview bytes after metadata changes.
    if (metadata.error || mutation.error) setContent(undefined);
  }, [metadata.error, mutation.error]);
  return <article className="preview" data-testid="artifact-preview"><h3>Artifact preview</h3>
    <ErrorNotice error={metadata.error || mutation.error} refresh={metadata.refresh} />
    {metadata.loading && !snapshot && <Loading />}
    {snapshot && <><dl className="facts">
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

export function VerificationPanel({ api, project, navigate, goal, epoch }: Screen & { goal: string; epoch: string }) {
  const info = useResource(project.id + goal, (signal) => api.verification(project.id, goal, signal), { epoch });
  return <section className="panel" data-testid="verification"><h2>Verification</h2>
    <p className="muted">Results that were checked independently of the step that produced them.</p>
    <ErrorNotice error={info.error} refresh={info.refresh} />
    <Listing resource={info} items={(data) => data.outcomes} empty="No verified outcomes yet.">
        {(data) => <ul className="rows">{data.outcomes.map((outcome) => <li className="row" key={outcome.outcome_id}>
          <div><strong>{human(outcome.task_id)}</strong><p>Verified <Time value={outcome.verified_at} />{outcome.reused_artifact ? " · Evidence reused" : ""}</p></div>
          <Status value={outcome.label.toUpperCase()} />
        </li>)}</ul>}</Listing>
      <h3>Verified action receipts</h3><Listing resource={info} items={(data) => data.receipts} empty="No verified publication receipt.">
        {(data) => <ul className="rows">{data.receipts.map((receipt) => <li className="row" key={receipt.action_id}>
          <div><strong className="mono">{receipt.operation}</strong><p className="mono">{receipt.receipt_digest}</p></div>
          <button className="btn" onClick={() => navigate({ page: "approval", id: receipt.action_id })}>Open receipt</button>
        </li>)}</ul>}</Listing>
  </section>;
}

export function LearningPanel({ api, project, goal, epoch }: { api: OwnerApi; project: Project; goal: string; epoch: string }) {
  const info = useResource(project.id + goal, (signal) => api.learning(project.id, goal, signal), { epoch });
  return <section className="panel" data-testid="learning"><h2>Learning (L0)</h2>
    <p className="muted">Notes for later study. They never change a plan, an action or a permission.</p>
    <ErrorNotice error={info.error} refresh={info.refresh} />
    <Listing resource={info} items={(data) => data.observations} empty="No linked learning observations yet.">
      {(data) => <ul className="rows">{data.observations.map((entry) => <li className="row" key={entry.context_id}>
        <div><strong>{human(entry.actual_strategy_id)}</strong><p>Actual outcome: {human(entry.actual_label)} · {human(entry.timing)}
          {entry.prospective_eligible ? " · Eligible diagnostic" : " · Not prospective evidence"}</p>
          {entry.advice?.learner_version && <p>Shadow version: <code>{entry.advice.learner_version}</code></p>}</div><Status value={entry.status} />
      </li>)}</ul>}</Listing>
  </section>;
}
