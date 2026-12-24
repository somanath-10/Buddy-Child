import { useState } from "react";
import { ApiError } from "../api";
import type { ActionDecision, ActionPayload, ActionPreview } from "../api";
import { canRevoke, revokeNotice } from "../logic";
import { ConfirmPanel, CopyButton, ErrorNotice, Heading, Loading, Status, TimeLeft, human, stamp, useConfirmFocus, type Screen } from "./common";
import { TargetReleasePanel } from "./TargetRelease";
import { useDeadline, useMutation, useResource } from "./resource";

// Every action here is a fixture. The title says what is proposed; the exact fields below are what is approved.
export function actionTitle(payload: ActionPayload): string {
  switch (payload.operation) {
    case "fake_publish": return "Publish to " + payload.target_id;
    case "github.publish_branch": return "Create a branch in " + payload.repository_id;
    case "github.create_pull_request": return "Open a pull request in " + payload.repository_id;
  }
}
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

export function ApprovalScreen({ api, project, navigate, id }: Screen & { id: string }) {
  const info = useResource(project.id + id, (signal) => api.action(project.id, id, signal));
  const receipt = useResource(project.id + id, (signal) => api.actionReceipt(project.id, id, signal), { poll: 7000 });
  // Being asked to wait says nothing about the action, so keep it in view. Any other failed read hides it.
  const limited = info.error instanceof ApiError && info.error.status === 429;
  const preview = info.error && !limited ? undefined : info.data;
  const receiptMismatch = preview && receipt.data && receipt.data.action_hash !== preview.action_hash;
  const execution = preview && !receipt.error && !receiptMismatch ? receipt.data : undefined;
  const receiptError = receipt.error || (receiptMismatch ? new ApiError(502, "ACTION_RECEIPT_UNVERIFIED") : undefined);
  const expired = useDeadline(preview?.expires_at);
  const mutation = useMutation();
  const [deciding, setDeciding] = useState<ActionDecision>();
  const [notice, setNotice] = useState("");
  // After a decision attempt, choose again only from a newly read preview.
  const [attempted, setAttempted] = useState<ActionPreview>();
  const current = preview !== attempted;
  const selectable = preview && current && !expired && preview.state === "NEEDS_APPROVAL" && preview.outcome === "NEEDS_APPROVAL";
  const revocable = current && canRevoke(preview, expired, receipt.data);
  const focus = useConfirmFocus(preview && deciding);
  function refresh() { setDeciding(undefined); info.refresh(); receipt.refresh(); }
  function commitDecision() {
    if (!preview || !deciding || expired) return;
    if (deciding === "revoke" ? !revocable : !selectable) return;
    const decision = deciding;
    void mutation.run(decision + ":" + preview.action_hash + ":" + preview.version, async ({ key, ownerEvent }) => {
      const [fresh, owner] = await Promise.all([
        api.action(project.id, id, undefined, true), api.me(undefined, true),
      ]);
      if (!samePreview(preview, fresh) || Date.parse(fresh.expires_at) <= Date.now()
        || owner.actor_id !== fresh.action.actor_scope_id || fresh.action.project_id !== project.id) {
        throw new ApiError(409, "ACTION_SCOPE_CHANGED");
      }
      return api.decideAction(project.id, preview, decision, key, ownerEvent);
    }, (decisionReceipt) => {
      setAttempted(preview);
      setNotice(revokeNotice(decisionReceipt.effect_state)
        ?? "Owner decision: " + human(decisionReceipt.state) + ". This does not prove that an external effect occurred.");
      refresh();
    }, (error) => {
      if (error instanceof ApiError && ([0, 409, 410].includes(error.status)
        || error.code === "ACTION_PREVIEW_UNVERIFIED" || error.code === "ACTION_DECISION_UNCONFIRMED")) { setAttempted(preview); refresh(); }
    }, (error) => error.code === "ACTION_DECISION_UNCONFIRMED");
  }
  return <div className="screen" data-testid="action-review">
    <Heading title={preview ? actionTitle(preview.action.payload) : "Approval review"}
      summary="You approve exactly what is shown here and nothing else. If it changes, Buddy must ask again." />
    <ErrorNotice error={info.error || mutation.error} refresh={refresh} />
    {info.loading && !preview && <Loading />}
    {notice && <div className="notice" role="status">{notice}</div>}
    {preview && <section className="panel">
      <div className="section-title"><h2>Exact action</h2><div className="actions">{!expired && preview.state === "NEEDS_APPROVAL" && <TimeLeft expires={preview.expires_at} />}<Status value={expired && preview.state === "NEEDS_APPROVAL" ? "EXPIRED" : preview.state} /></div></div>
      <dl className="facts facts-exact">
        <PayloadFields payload={preview.action.payload} />
        <div><dt>Operation</dt><dd><code>{preview.action.payload.operation}</code></dd></div>
        <div><dt>Action hash</dt><dd><code>{preview.action_hash}</code> <CopyButton value={preview.action_hash} name="action hash" /></dd></div>
        <div><dt>Expires</dt><dd title={preview.expires_at}>{stamp(preview.expires_at)}</dd></div>
        <div><dt>Policy decision</dt><dd>{human(preview.outcome)} · {human(preview.reason)}</dd></div>
        <div><dt>Versions</dt><dd>Plan {preview.action.plan_revision} · policy {preview.policy_version ?? "–"} · action {preview.version}</dd></div>
        <div><dt>Scoped project</dt><dd>{project.name}</dd></div>
      </dl>
      <div className="notice notice-risk">This is a synthetic action in the local fixture. Declining, revoking or cancelling does not delete an effect already created. A branch and a pull request need separate approvals.</div>
      {!deciding && <div className="actions decision-bar">{selectable && <>
        <button className="btn btn-primary" ref={focus.trigger("approve")} onClick={() => { mutation.clear(); setDeciding("approve"); }}>Approve exact action</button>
        <button className="btn" ref={focus.trigger("decline")} onClick={() => { mutation.clear(); setDeciding("decline"); }}>Decline exact action</button>
      </>}{revocable && <button className="btn btn-danger" ref={focus.trigger("revoke")} onClick={() => { mutation.clear(); setDeciding("revoke"); }}>Revoke approval</button>}
        <button className="btn" onClick={refresh}>Refresh from server</button>
        <button className="btn" onClick={() => navigate({ page: "goal", id: preview.action.goal_id })}>Back to goal</button></div>}
      {deciding && <ConfirmPanel panel={focus.panel} prompt={<>Confirm <strong>{deciding}</strong> for this exact hash:</>}><code>{preview.action_hash}</code>
        <div className="actions"><button className="btn btn-primary" disabled={mutation.busy || !(deciding === "revoke" ? revocable : selectable)} onClick={commitDecision}>Confirm decision</button>
          <button className="btn" disabled={mutation.busy} onClick={() => setDeciding(undefined)}>Back to review</button></div></ConfirmPanel>}
    </section>}
    <section className="panel"><h2>Execution receipt</h2>
      <p className="muted">Your approval allows the action. This shows whether it actually ran.</p>
      <ErrorNotice error={receiptError} refresh={refresh} />
      {receipt.loading && !execution ? <Loading /> : !execution ? preview && <div className="notice notice-risk" data-testid="receipt-unavailable">
        Receipt unavailable. Whether this action ran is not known.{revocable && " You can still revoke the approval, but that does not undo an effect already created."}</div> : <>
        <Status value={execution.state} />
        {execution.receipt_digest && <p>Receipt digest <code>{execution.receipt_digest}</code></p>}
        {["UNKNOWN", "RECONCILING", "MANUAL_REVIEW"].includes(execution.state) &&
          <div className="notice notice-risk">The effect is unresolved. Do not infer success, failure, or rollback from this state.</div>}
      </>}
    </section>
    {preview && execution?.state === "MANUAL_REVIEW" && <TargetReleasePanel api={api} project={project} preview={preview} />}
  </div>;
}
