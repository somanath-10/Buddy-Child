import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { Approval } from '../api/client';

interface Props {
  approval: Approval | null;
  runId: string | null;
  onDecision: () => Promise<void>;
  onError: (error: unknown) => void;
}

export function ApprovalCard({ approval, runId, onDecision, onError }: Props) {
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<string | null>(null);
  useEffect(() => {
    setPreview(null);
  }, [approval?.id]);

  async function decide(decision: 'approve' | 'deny') {
    if (!approval || busy) return;
    setBusy(true);
    try {
      await api.decide(approval, decision);
      await onDecision();
    } catch (error) {
      onError(error);
    } finally {
      setBusy(false);
    }
  }

  async function loadPreview() {
    if (!runId) return;
    try {
      setPreview(JSON.stringify(await api.preview(runId), null, 2));
    } catch (error) {
      onError(error);
    }
  }

  return (
    <section
      className={`approval-card ${approval ? 'pending' : ''}`}
      aria-labelledby="approval-title"
    >
      <div className="section-label">
        <span className={`dot ${approval ? 'amber' : ''}`} /> Permission control
      </div>
      <h2 id="approval-title">
        {approval ? 'Your approval is required.' : 'You stay in control.'}
      </h2>
      <p className="muted">
        {approval
          ? 'Review this exact action. Approval applies once. Denial stops the run.'
          : 'Every model request, read, edit, and command pauses here for a fresh decision.'}
      </p>
      {approval ? (
        <>
          <div className="action-title">{approval.action}</div>
          <pre className="action-details">{JSON.stringify(approval.details, null, 2)}</pre>
          {approval.action === 'Send context to the local model' && (
            <button className="text-button" onClick={loadPreview}>
              Inspect full model request ↗
            </button>
          )}
          {preview && (
            <details open>
              <summary>Exact model request</summary>
              <pre className="action-details">{preview}</pre>
            </details>
          )}
          <div className="approval-buttons">
            <button className="primary" disabled={busy} onClick={() => decide('approve')}>
              Approve this action
            </button>
            <button className="danger" disabled={busy} onClick={() => decide('deny')}>
              Deny & stop
            </button>
          </div>
        </>
      ) : (
        <div className="permission-note">
          <span>✓</span>
          <div>
            No automatic approvals
            <br />
            <small>Decisions are enforced by the server.</small>
          </div>
        </div>
      )}
    </section>
  );
}
