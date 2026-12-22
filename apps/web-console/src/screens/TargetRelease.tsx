import { useState } from "react";
import type { ActionPreview } from "../api";
import { ConfirmPanel, ErrorNotice, stamp, useConfirmFocus, type Screen } from "./common";
import { useMutation, useResource } from "./resource";

// Shown only while an effect is in manual review. The server decides whether a release is possible.
export function TargetReleasePanel({ api, project, preview }: Pick<Screen, "api" | "project"> & { preview: ActionPreview }) {
  const id = preview.action.action_id;
  const status = useResource(project.id + id, (signal) => api.targetRelease(project.id, id, signal), { poll: 15_000 });
  const mutation = useMutation();
  const [confirming, setConfirming] = useState(false);
  const shown = status.error ? undefined : status.data;
  const available = shown?.state === "AVAILABLE";
  const focus = useConfirmFocus(available && confirming ? "release" : undefined);
  function release() {
    if (!shown || !available) return;
    void mutation.run("release:" + preview.action_hash + ":" + shown.attempt_no,
      ({ key, ownerEvent }) => api.releaseTarget(project.id, preview, shown, key, ownerEvent),
      () => { setConfirming(false); status.refresh(); },
      () => { setConfirming(false); status.refresh(); },
      (error) => error.code === "TARGET_RELEASE_UNCONFIRMED");
  }
  return <section className="panel stack" data-testid="target-release"><h2>Stuck target</h2>
    <ErrorNotice error={mutation.error || status.error} refresh={status.refresh} />
    {shown?.state === "UNAVAILABLE" && <p>The target stays reserved. It can be released only after this goal ends.</p>}
    {shown?.state === "WAITING" && <p>The target stays reserved while a late result could still arrive. You can release it after {stamp(shown.available_at)}.</p>}
    {shown?.state === "AUTHORIZED" && <p role="status">Release recorded. Buddy checks for proof once more, then frees the target. If the provider does not answer, this can take about 30 minutes.</p>}
    {shown?.state === "RELEASED" && <p role="status">You released this target. Whether the action took effect is still not known.</p>}
    {available && <>
      <p>Buddy could not prove whether this action took effect. Look at the target yourself before you release it for other work.</p>
      {confirming ? <ConfirmPanel panel={focus.panel} prompt="Have you checked the target yourself? Releasing it does not undo, repeat or confirm this action.">
        <div className="actions"><button className="btn btn-danger" disabled={mutation.busy} onClick={release}>I checked it, release the target</button>
          <button className="btn" disabled={mutation.busy} onClick={() => setConfirming(false)}>Keep it reserved</button></div></ConfirmPanel>
        : <div className="actions"><button className="btn" ref={focus.trigger("release")} onClick={() => { mutation.clear(); setConfirming(true); }}>Release target</button></div>}
    </>}
  </section>;
}
