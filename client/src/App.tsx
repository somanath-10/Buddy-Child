import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { api, setSessionToken } from './api/client';
import type { Run, RunDetail, Patch } from './api/client';
import { ApprovalCard } from './components/ApprovalCard';

const active = new Set(['queued', 'running', 'waiting_approval', 'cancelling', 'applying']);
const title = (value: string) => value.replaceAll('_', ' ');

export function App() {
  const [connected, setConnected] = useState(false);
  const [token, setToken] = useState('');
  const [runs, setRuns] = useState<Run[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [project, setProject] = useState('');
  const [task, setTask] = useState('');
  const [verify, setVerify] = useState('');
  const [network, setNetwork] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [patch, setPatch] = useState<Patch | null>(null);

  const onError = useCallback(
    (value: unknown) => setError(value instanceof Error ? value.message : String(value)),
    [],
  );
  const refresh = useCallback(async () => {
    setRuns(await api.runs());
    if (selected) setDetail(await api.run(selected));
  }, [selected]);

  useEffect(() => {
    if (!connected) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        if (!disposed) await refresh();
      } catch (value) {
        if (!disposed) onError(value);
      }
      if (!disposed) timer = setTimeout(poll, 1500);
    }
    void poll();
    return () => {
      disposed = true;
      clearTimeout(timer);
    };
  }, [connected, refresh, onError]);

  async function connect(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    setSessionToken(token);
    try {
      setRuns(await api.runs());
      setConnected(true);
      setToken('');
    } catch (value) {
      onError(value);
    } finally {
      setBusy(false);
    }
  }

  async function create(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const run = await api.create({
        project_path: project,
        task,
        verify_command: verify || null,
        allow_network: network,
        max_steps: 80,
        max_minutes: 60,
      });
      setSelected(run.id);
      setDetail(null);
      setPatch(null);
      setRuns(await api.runs());
    } catch (value) {
      onError(value);
    } finally {
      setBusy(false);
    }
  }

  async function action(kind: 'cancel' | 'apply' | 'patch') {
    if (!selected) return;
    try {
      setError('');
      if (kind === 'patch') setPatch(await api.patch(selected));
      else {
        await api[kind](selected);
        await refresh();
      }
    } catch (value) {
      onError(value);
    }
  }

  const running = runs.some((run) => active.has(run.status));
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="/" aria-label="Local Coder Studio home">
          <span className="brand-mark">⌘</span>
          <span>
            LOCAL CODER<small>STUDIO / 01</small>
          </span>
        </a>
        <div className="workspace-label">WORKSPACE</div>
        <button
          className={`nav-item ${!selected ? 'selected' : ''}`}
          onClick={() => {
            setSelected(null);
            setDetail(null);
            setPatch(null);
          }}
        >
          <span>＋</span> New coding task
        </button>
        <div className="workspace-label history-label">
          RUN HISTORY <span>{runs.length.toString().padStart(2, '0')}</span>
        </div>
        <div className="run-list">
          {!runs.length && (
            <p className="sidebar-empty">
              Your coding sessions
              <br />
              will appear here.
            </p>
          )}
          {runs.map((run) => (
            <button
              key={run.id}
              className={`run-item ${selected === run.id ? 'selected' : ''}`}
              onClick={() => {
                setSelected(run.id);
                setDetail(null);
                setPatch(null);
              }}
            >
              <span className="run-name">{run.spec.task}</span>
              <small>
                <span className={`dot ${run.status === 'waiting_approval' ? 'amber' : ''}`} />
                {title(run.status)}
              </small>
            </button>
          ))}
        </div>
        <div className="sidebar-footer">
          <span className="dot" /> On your Mac<small>Local inference · isolated workspaces</small>
        </div>
      </aside>

      <main>
        <header className="topbar">
          <span>
            WORKBENCH <span className="slash">/</span> {selected ? 'RUN DETAIL' : 'NEW TASK'}
          </span>
          {selected && (
            <button
              className="secondary new-task-button"
              onClick={() => {
                setSelected(null);
                setDetail(null);
                setPatch(null);
              }}
            >
              New task
            </button>
          )}
          <span className="local-badge">
            <span className="dot" /> LOCAL ONLY
          </span>
        </header>
        <div className="page-content">
          <div className="page-heading">
            <div className="eyebrow">YOUR CODE. YOUR DECISIONS.</div>
            <h1>{selected ? 'Watch the work.' : 'Build with a second mind.'}</h1>
            <p className="subtitle">A local coding agent that asks before it acts.</p>
          </div>
          {error && (
            <div className="error" role="alert">
              {error}
              <button onClick={() => setError('')} aria-label="Dismiss error">
                ×
              </button>
            </div>
          )}
          <div className="workbench-grid">
            <div className="main-column">
              {!connected ? (
                <section className="panel connect-panel">
                  <div className="section-label">01 / CONNECT</div>
                  <h2>Connect to your local server.</h2>
                  <p className="muted">
                    Paste the session token printed by <code>./scripts/start</code>. It stays in
                    memory for this page.
                  </p>
                  <form onSubmit={connect}>
                    <label htmlFor="token">Local session token</label>
                    <input
                      id="token"
                      type="password"
                      value={token}
                      onChange={(e) => setToken(e.target.value)}
                      autoComplete="off"
                      required
                      placeholder="Paste your session token"
                    />
                    <button className="primary" disabled={busy}>
                      Connect to Studio <span>↗</span>
                    </button>
                  </form>
                </section>
              ) : !selected ? (
                <section className="panel">
                  <div className="section-label">01 / DEFINE THE TASK</div>
                  <form onSubmit={create}>
                    <label htmlFor="project">Project directory</label>
                    <input
                      id="project"
                      value={project}
                      onChange={(e) => setProject(e.target.value)}
                      placeholder="/Users/you/projects/my-app"
                      required
                    />
                    <p className="field-note">
                      Source files are copied into an isolated workspace.
                    </p>
                    <label htmlFor="task">What should we work on?</label>
                    <textarea
                      id="task"
                      value={task}
                      onChange={(e) => setTask(e.target.value)}
                      placeholder="Describe the feature, bug, or refactor. Include the behavior you expect."
                      required
                      rows={5}
                    />
                    <label htmlFor="verify">
                      Verification command <span className="optional">recommended</span>
                    </label>
                    <input
                      id="verify"
                      value={verify}
                      onChange={(e) => setVerify(e.target.value)}
                      placeholder="npm test   or   python3 -m unittest -v"
                    />
                    <label className="checkbox">
                      <input
                        type="checkbox"
                        checked={network}
                        onChange={(e) => setNetwork(e.target.checked)}
                      />
                      <span>
                        Allow network for approved shell commands
                        <small>
                          For dependency downloads. Approval is still required for every command.
                        </small>
                      </span>
                    </label>
                    <button className="primary submit" disabled={busy || running}>
                      Create task <span>↗</span>
                    </button>
                    {running && (
                      <p className="field-note">
                        Finish or cancel the active run before starting another.
                      </p>
                    )}
                  </form>
                </section>
              ) : detail ? (
                <section className="panel">
                  <div className="run-heading">
                    <div className="section-label">01 / EXECUTION</div>
                    <span
                      className={`status ${detail.run.status === 'waiting_approval' ? 'waiting' : ''}`}
                    >
                      {title(detail.run.status)}
                    </span>
                  </div>
                  <h2 className="task-title">{detail.run.spec.task}</h2>
                  <p className="path">{detail.run.spec.project_path}</p>
                  <div className="timeline" aria-live="polite">
                    {detail.events
                      .filter((e) =>
                        [
                          'progress',
                          'approval_requested',
                          'denied',
                          'approved',
                          'apply_failed',
                          'applied',
                        ].includes(e.kind),
                      )
                      .map((event) => (
                        <div key={event.sequence} className={`event ${event.kind}`}>
                          <span className="event-index">
                            {event.sequence.toString().padStart(2, '0')}
                          </span>
                          <pre>
                            {String(
                              event.payload.text ??
                                event.payload.action ??
                                event.payload.error ??
                                title(event.kind),
                            )}
                          </pre>
                        </div>
                      ))}
                    {!detail.events.length && <p className="muted">Preparing the run…</p>}
                  </div>
                  {detail.run.result?.summary ? (
                    <p className="result-summary">{String(detail.run.result.summary)}</p>
                  ) : null}
                  <div className="run-actions">
                    {active.has(detail.run.status) && (
                      <button className="secondary" onClick={() => action('cancel')}>
                        Stop run
                      </button>
                    )}
                    {detail.run.result && (
                      <button className="secondary" onClick={() => action('patch')}>
                        Review patch
                      </button>
                    )}
                    {detail.run.status === 'verified' && (
                      <button className="primary" onClick={() => action('apply')}>
                        Request apply approval
                      </button>
                    )}
                  </div>
                  {patch && (
                    <details open className="patch">
                      <summary>Changes · {patch.files.length} files</summary>
                      <pre>{patch.patch || 'No source changes.'}</pre>
                    </details>
                  )}
                </section>
              ) : (
                <section className="panel">
                  <p className="muted">Loading run…</p>
                </section>
              )}
              <div className="bottom-note">
                <span>⌁</span> Original files remain intact until you approve applying a patch.
              </div>
            </div>
            <aside className="details-column">
              <ApprovalCard
                approval={detail?.approval ?? null}
                runId={selected}
                onDecision={refresh}
                onError={onError}
              />
              <section className="model-card">
                <div className="section-label">THE ENGINE</div>
                <div className="model-name">
                  Qwen3.5 <span>9B</span>
                </div>
                <p className="muted">Huihui abliterated · Q4_K_M</p>
                <div className="model-row">
                  <span>Runtime</span>
                  <strong>Ollama / Metal</strong>
                </div>
                <div className="model-row">
                  <span>Context</span>
                  <strong>16,384 tokens</strong>
                </div>
                <div className="model-row">
                  <span>Active runs</span>
                  <strong>1 at a time</strong>
                </div>
                <a href="/docs" target="_blank" rel="noreferrer">
                  Explore API documentation ↗
                </a>
              </section>
            </aside>
          </div>
          <footer>
            LOCAL CODER STUDIO <span>Built for deliberate work.</span>
          </footer>
        </div>
      </main>
    </div>
  );
}
