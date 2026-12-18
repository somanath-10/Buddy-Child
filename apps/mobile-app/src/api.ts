const origin = process.env.EXPO_PUBLIC_BUDDY_API_ORIGIN ?? 'http://127.0.0.1:8014';

export type Project = { id: string; name: string };
export type Goal = {
  id: string; intent: string; target: string | null; status: string; version: number;
  created_at: string; draft_id: string; criteria: string[];
};
export type Draft = {
  id: string; status: 'DRAFT' | 'CLARIFY' | 'COMMITTED'; version: number; intent: string;
  target: string | null; criteria: string[]; ambiguities: string[];
};
export type Action = {
  action: {
    action_id: string; goal_id: string; project_id: string; task_id: string;
    actor_scope_id: string; plan_revision: number; payload: Record<string, string>;
  };
  action_hash: string; version: number; policy_version: number | null; expires_at: string;
  outcome: string; reason: string; state: string;
};
export type Receipt = { state: string; updated_at: string | null; receipt_digest: string | null };
export type Page<T> = { items: T[]; next_cursor?: string | null };
export type Identity = { actor_id: string };
export type Decision = 'approve' | 'decline' | 'revoke';
export type Notice = {
  notification_id: string; template_id: string; subject_ref: string; priority: 'P0' | 'P1' | 'P2';
  goal_id: string; goal_status: string; read_at: string | null;
  deliveries: { channel: string; state: string; attempts: number; error_code: string | null }[];
};
type ActionSummary = { action_id: string; state: string };
type Json = Record<string, unknown>;

export class ApiError extends Error {
  constructor(readonly status: number, message: string) { super(message); }
}

export function validToken(token: string): boolean {
  return /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(token) && token.length <= 2048;
}

export class Buddy {
  constructor(private readonly token: string) {
    if (!/^http:\/\/127\.0\.0\.1:[0-9]{2,5}$/.test(origin) || !validToken(token)) {
      throw new ApiError(400, 'Use a loopback fixture session.');
    }
  }

  private async call<T>(route: string, method = 'GET', body?: Json, key?: string): Promise<T> {
    const timeout = new AbortController();
    const timer = setTimeout(() => timeout.abort(), 6000);
    try {
      const response = await fetch(origin + '/api/v1' + route, {
        method, signal: timeout.signal, redirect: 'error',
        headers: {
          Accept: 'application/json',
          Authorization: 'Bearer ' + this.token,
          ...(body ? { 'Content-Type': 'application/json' } : {}),
          ...(key ? { 'Idempotency-Key': key } : {}),
        },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
      if (!response.ok) {
        const messages: Record<number, string> = {
          401: 'Session not accepted. Sign in with a current local fixture token.',
          404: 'This item is not available in the current project.',
          409: 'This changed on the server. Refresh and review the current version.',
          410: 'This review expired or is no longer valid.',
          429: 'Too many requests. Give the fixture a moment.',
        };
        throw new ApiError(response.status, messages[response.status] ?? 'Buddy did not accept this request.');
      }
      return await response.json() as T;
    } catch (error) {
      if (error instanceof ApiError) throw error;
      throw new ApiError(0, 'Local Buddy is unreachable. Refresh to check the server state.');
    } finally {
      clearTimeout(timer);
    }
  }

  me = () => this.call<Identity>('/me');
  projects = () => this.call<Page<Project>>('/projects');
  goals = (p: string) => this.call<Page<Goal>>('/goals?project_id=' + encodeURIComponent(p));
  goal = (p: string, id: string) => this.call<Goal>(scoped('goals', id, p));
  intent = (p: string, transcript: string) =>
    this.call<Draft>('/intent-drafts', 'POST', { project_id: p, owner_words: transcript });
  commit = (p: string, draft: Draft) => this.call<{ goal_id: string }>('/goals', 'POST',
    { project_id: p, draft_id: draft.id, expected_version: draft.version },
    'native-draft:' + draft.id + ':' + draft.version);
  cancel = (p: string, goal: Goal) => this.call<{ status: string }>(
    scoped('goals', goal.id, p, '/cancel'), 'POST', { expected_version: goal.version },
    'native-cancel:' + goal.id + ':' + goal.version);
  actions = (p: string, goalId: string) =>
    this.call<Page<ActionSummary>>(scoped('goals', goalId, p, '/actions'));
  action = (p: string, id: string) => this.call<Action>(scoped('actions', id, p));
  receipt = (p: string, id: string) => this.call<Receipt>(scoped('actions', id, p, '/receipt'));
  notices = (p: string) => this.call<Page<Notice>>('/notifications?project_id=' + encodeURIComponent(p));
  read = (p: string, id: string) => this.call<Notice>(scoped('notifications', id, p, '/read'), 'POST');

  async decide(p: string, preview: Action, decision: Decision) {
    const id = preview.action.action_id;
    const current = await this.action(p, id);
    if (!samePreview(preview, current) || !available(current, decision)) {
      throw new ApiError(409, 'The exact review changed. Refresh before deciding.');
    }
    // Stable for transport retries of this already-issued server action/version, not an auth token.
    const suffix = current.version * 3 + ['approve', 'decline', 'revoke'].indexOf(decision);
    const approval = id.slice(0, -6) + suffix.toString(16).padStart(6, '0');
    return this.call<{ state: string }>(
      scoped('actions', id, p, decision === 'revoke' ? '/revoke' : '/approval'), 'POST',
      { schema_version: 2, approval_id: approval, action_id: id, action_hash: current.action_hash,
        project_id: p, actor_scope_id: current.action.actor_scope_id,
        policy_version: current.policy_version, expected_version: current.version,
        expires_at: current.expires_at, decision },
      'native-action:' + id + ':' + current.version + ':' + decision);
  }
}

function scoped(collection: string, id: string, p: string, suffix = ''): string {
  return '/' + collection + '/' + encodeURIComponent(id) + suffix + '?project_id=' + encodeURIComponent(p);
}

export function available(a: Action, choice: Decision): boolean {
  return a.policy_version !== null && a.outcome === 'NEEDS_APPROVAL'
    && Date.parse(a.expires_at) > Date.now()
    && (choice === 'revoke' ? a.state === 'APPROVED' : a.state === 'NEEDS_APPROVAL');
}

function samePreview(a: Action, b: Action): boolean {
  return a.action.action_id === b.action.action_id
    && a.action.project_id === b.action.project_id
    && a.action.actor_scope_id === b.action.actor_scope_id
    && a.action_hash === b.action_hash && a.version === b.version
    && a.policy_version === b.policy_version && a.expires_at === b.expires_at
    && a.state === b.state && a.outcome === b.outcome;
}
