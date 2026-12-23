import type { FetchRequestInit } from 'expo/fetch';
import * as check from './api-response.ts';
const origin = process.env.EXPO_PUBLIC_BUDDY_API_ORIGIN ?? 'http://127.0.0.1:8014';

export type Project = { id: string; name: string };
export type Goal = {
  id: string; intent: string; target: string | null; status: string; version: number;
  created_at: string; draft_id: string; criteria: string[];
};
export type Intent = 'review_repository' | 'explain' | 'clarify';
export type GoalCommitOptions = { project_id: string; intent: 'review_repository'; targets: string[]; criteria: string[] };
export type DraftEdit = { intent: Intent; target: string | null; criteria: string[] };
export type Draft = {
  id: string; status: 'DRAFT' | 'CLARIFY' | 'COMMITTED'; version: number; intent: Intent;
  target: string | null; criteria: string[]; ambiguities: string[];
};
export type Action = {
  action: {
    schema_version: 2; action_id: string; goal_id: string; project_id: string; task_id: string;
    actor_scope_id: string; plan_revision: number; payload: Record<string, string>;
  };
  action_hash: string; version: number; policy_version: number | null; expires_at: string;
  outcome: string; reason: string; state: string;
};
export type Receipt = { state: string; updated_at: string | null; receipt_digest: string | null };
export type Page<T> = { items: T[]; next_cursor?: string | null };
export type Identity = { actor_id: string };
export type Decision = 'approve' | 'decline' | 'revoke';
export type RevokeEffect = 'NOT_STARTED' | 'EXECUTING' | 'SUCCEEDED' | 'FAILED' | 'UNKNOWN';
export type Question = {
  schema_version: 2; question_id: string; project_id: string; goal_id: string; task_id: string | null;
  plan_revision: number; kind: 'choice' | 'clarification' | 'evidence_review'; question_text_ref: string;
  choice_ids: string[]; expires_at: string; state: 'OPEN' | 'ANSWERED' | 'DECLINED' | 'EXPIRED' | 'CANCELLED';
  version: number; decision_digest: string;
};
export type Reply = { kind: 'decline' } | { kind: 'choice'; choice: string } | { kind: 'reaffirm' };
export type Notice = {
  notification_id: string; project_id: string; template_id: string; subject_ref: string; priority: 'P0' | 'P1' | 'P2';
  subject_kind: 'owner_question' | 'action_approval' | 'completion' | 'failure' | 'progress';
  goal_id: string; goal_status: string; read_at: string | null;
  deliveries: { channel: string; state: string; attempts: number; error_code: string | null }[];
};
type Json = Record<string, unknown>;

export class ApiError extends Error {
  readonly status: number;
  readonly identityDenied: boolean;
  readonly code: string;
  constructor(status: number, message: string, identityDenied = false, code = '') {
    super(message); this.status = status; this.identityDenied = identityDenied; this.code = code;
  }
}

const AUTHORING_MESSAGES: Record<string, string> = {
  DRAFT_REQUEST_PENDING: 'Draft preparation is pending. Retry these same words to check again.',
  MODEL_CAPACITY_BUSY: 'Buddy is busy with other requests, so nothing was started. Try these same words again shortly.',
  MODEL_INPUT_LIMIT: 'This text is too long for the model. Shorten it and try again.',
  MODEL_BUDGET_DENIED: 'This project’s model spending cap was reached, so the model was not called. Preparing it again can work once earlier use falls outside the cap’s period.',
  GOAL_ADMISSION_FULL: 'This project has reached its limit of unfinished goals. An existing goal must finish or be cancelled before this one can start; waiting alone won’t help.',
  GOAL_INTENT_UNSUPPORTED: 'The local runner supports repository review only. Edit the draft before committing.',
  GOAL_TARGET_UNAVAILABLE: 'This repository target is not available to the local runner. Edit the draft to use a configured target.',
  GOAL_CRITERIA_UNSUPPORTED: 'These criteria are not supported by the local runner. Edit the draft before committing.',
  GOAL_RUNTIME_UNAVAILABLE: 'The local goal runner is unavailable. The draft was not committed.',
};
function authoringMessage(code: string): string | undefined {
  if (Object.prototype.hasOwnProperty.call(AUTHORING_MESSAGES, code)) return AUTHORING_MESSAGES[code];
  return code.startsWith('MODEL_')
    ? 'The model could not prepare this draft, and that result is final. Preparing it again starts a new attempt.' : undefined;
}

export function validToken(token: string): boolean {
  return /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(token) && token.length <= 2048;
}

export class Buddy {
  private readonly token: string;
  private readonly transport: (url: string, init: FetchRequestInit) => Promise<Response>;
  constructor(token: string, transport: (url: string, init: FetchRequestInit) => Promise<Response>) {
    this.token = token;
    this.transport = transport;
    if (!/^http:\/\/127\.0\.0\.1:[0-9]{2,5}$/.test(origin) || !validToken(token)) {
      throw new ApiError(400, 'Use a loopback fixture session.');
    }
  }

  private async call<T>(route: string, valid: check.Guard<T>, method = 'GET', body?: Json, key?: string, expectedStatus?: number): Promise<T> {
    const timeout = new AbortController();
    const timer = setTimeout(() => timeout.abort(), 6000);
    try {
      const response = await this.transport(origin + '/api/v1' + route, {
        method, signal: timeout.signal, redirect: 'error', credentials: 'omit',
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
        // Only a verified gateway code, not arbitrary error text, may invalidate a saved session.
        let code = '';
        const authoring = method === 'POST' && ['/intent-drafts', '/goals'].includes(route);
        if (response.status === 403 || (authoring && [409, 422, 429, 503].includes(response.status))) {
          try {
            const data = await check.boundedJson(response, 4096);
            if (typeof data === 'object' && data !== null && !Array.isArray(data) && 'code' in data
              && typeof data.code === 'string' && /^[A-Z][A-Z0-9_]{0,63}$/.test(data.code)) code = data.code;
          } catch { /* Unstructured errors have no authority. */ }
        }
        const specific = authoring ? authoringMessage(code) : undefined;
        if (specific) throw new ApiError(response.status, specific, false, code);
        const denied = response.status === 403 && code === 'IDENTITY_DENIED';
        throw new ApiError(response.status, denied ? 'Your local identity is no longer accepted. Sign in again.'
          : messages[response.status] ?? 'Buddy did not accept this request.', denied, code);
      }
      try {
        if (expectedStatus !== undefined && response.status !== expectedStatus) throw new Error();
        const value = await check.boundedJson(response, 512 * 1024);
        if (!valid(value)) throw new Error();
        return value;
      } catch {
        throw new ApiError(502, 'Buddy returned an unreadable or unexpected response. Refresh to check the server state.');
      }
    } catch (error) {
      timeout.abort(); // Stop native reads of rejected, oversized or ignored error bodies.
      if (error instanceof ApiError) throw error;
      throw new ApiError(0, 'Local Buddy is unreachable. Refresh to check the server state.');
    } finally {
      clearTimeout(timer);
    }
  }

  me = () => this.call('/me', check.identity);
  projects = (cursor?: string) => this.call('/projects?limit=20' + pageAfter('cursor', cursor), check.page(check.project, 20));
  goals = (p: string, cursor?: string) => this.call('/goals?project_id=' + encodeURIComponent(p) + '&limit=20' + pageAfter('cursor', cursor), check.page(check.goal(p), 20));
  goal = (p: string, id: string) => this.call(scoped('goals', id, p), check.goal(p, id));
  goalCommitOptions = (p: string) => this.call('/goal-commit-options?project_id=' + encodeURIComponent(p), check.goalCommitOptions(p));
  intent = (p: string, transcript: string, key: string) =>
    this.call('/intent-drafts', check.draft(p), 'POST', { project_id: p, owner_words: transcript }, key, 201);
  draft = (p: string, id: string) => this.call(scoped('intent-drafts', id, p), check.draft(p, id));
  editDraft = (p: string, draft: Draft, fields: DraftEdit) => this.call(scoped('intent-drafts', draft.id, p),
    check.draft(p, draft.id, draft.version + 1), 'PATCH', {
      expected_version: draft.version, ...fields, constraints: { deploy: false }, ambiguities: [], confidence: null,
    }, undefined, 200);
  // The server keeps at most three questions per goal and lists them all.
  questions = (p: string, goal: string) => this.call(scoped('goals', goal, p, '/questions'), check.page(check.question(p, goal), 3, false));
  question = (p: string, goal: string, id: string) => this.call(scoped('questions', id, p), check.question(p, goal, id));
  async answer(p: string, goal: Goal, shown: Question, reply: Reply, key: string) {
    const id = shown.question_id;
    const q = await this.call(scoped('questions', id, p), check.question(p, goal.id, id));
    if (!openQuestion(q) || shown.state !== 'OPEN' || shown.project_id !== p || shown.goal_id !== goal.id
      || q.version !== shown.version || q.decision_digest !== shown.decision_digest || q.expires_at !== shown.expires_at
      || q.task_id !== shown.task_id || q.plan_revision !== shown.plan_revision || q.kind !== shown.kind
      || q.question_text_ref !== shown.question_text_ref || JSON.stringify(q.choice_ids) !== JSON.stringify(shown.choice_ids)) {
      throw new ApiError(409, 'The question changed. Refresh the goal before answering.');
    }
    let body: Json;
    if (reply.kind === 'decline') body = { response_kind: 'decline' };
    else if (reply.kind === 'reaffirm' && q.kind === 'clarification') {
      const current = await this.goal(p, goal.id);
      if (current.draft_id !== goal.draft_id) throw new ApiError(409, 'The committed draft changed. Refresh the goal.');
      body = { response_kind: 'answer', answer_ref: 'draft:' + current.draft_id };
    } else if (reply.kind === 'choice' && q.choice_ids.includes(reply.choice)) {
      body = { response_kind: 'choice', choice_id: reply.choice };
    } else throw new ApiError(409, 'Select a response offered by this question.');
    if (!openQuestion(q)) throw new ApiError(410, 'This question expired.');
    return this.call(scoped('questions', id, p, '/answer'), check.answerReceipt(id, reply.kind === 'decline'), 'POST',
      { schema_version: 2, decision_digest: q.decision_digest, expected_version: q.version, ...body }, key, 202);
  }
  commit = (p: string, draft: Draft) => this.call('/goals', check.committed, 'POST',
    { project_id: p, draft_id: draft.id, expected_version: draft.version },
    'native-draft:' + draft.id + ':' + draft.version, 202);
  cancel = (p: string, goal: Goal) => this.call(
    scoped('goals', goal.id, p, '/cancel'), check.cancelled(goal.id), 'POST', { expected_version: goal.version },
    'native-cancel:' + goal.id + ':' + goal.version, 202);
  actions = (p: string, goalId: string) =>
    this.call(scoped('goals', goalId, p, '/actions'), check.page(check.actionSummary, 6, false));
  action = (p: string, id: string) => this.call(scoped('actions', id, p), check.action(p, id));
  async review(p: string, id: string, goalId: string) {
    const action = await this.action(p, id);
    if (action.action.goal_id !== goalId) throw new ApiError(502, 'This action does not match the selected goal.');
    // An unreadable or mismatched receipt proves nothing about the effect, and must not hide the action.
    const receipt: Receipt | null = await this.call(scoped('actions', id, p, '/receipt'), check.receipt(id, action.action_hash))
      .catch((error: unknown) => {
        if (error instanceof ApiError && (error.status === 401 || error.identityDenied)) throw error;
        return null;
      });
    return { action, receipt };
  }
  async reviewNotice(p: string, notice: Notice) {
    if (!check.notice(p)(notice) || notice.subject_kind !== 'action_approval') {
      throw new ApiError(409, 'This notice does not reference an approval in the selected project.');
    }
    return this.review(p, notice.subject_ref, notice.goal_id);
  }
  notices = (p: string, cursor?: string) => this.call('/notifications?project_id=' + encodeURIComponent(p) + '&limit=20' + pageAfter('after', cursor), check.page(check.notice(p), 20));
  read = (p: string, id: string) => this.call(scoped('notifications', id, p, '/read'), check.notice(p, id), 'POST');

  async decide(p: string, preview: Action, decision: Decision) {
    const id = preview.action.action_id;
    const current = await this.action(p, id);
    if (!samePreview(preview, current) || !available(current, decision)) {
      throw new ApiError(409, 'The exact review changed. Refresh before deciding.');
    }
    // Stable for transport retries of this already-issued server action/version, not an auth token.
    const suffix = current.version * 3 + ['approve', 'decline', 'revoke'].indexOf(decision);
    const approval = id.slice(0, -6) + suffix.toString(16).padStart(6, '0');
    return this.call(
      scoped('actions', id, p, decision === 'revoke' ? '/revoke' : '/approval'), check.decisionReceipt(id, approval, decision, current.version), 'POST',
      { schema_version: 2, approval_id: approval, action_id: id, action_hash: current.action_hash,
        project_id: p, actor_scope_id: current.action.actor_scope_id,
        policy_version: current.policy_version, expected_version: current.version,
        expires_at: current.expires_at, decision },
      'native-action:' + id + ':' + current.version + ':' + decision, 202);
  }
}

export function goalCommitIssue(options: GoalCommitOptions, draft: Pick<Draft, 'intent' | 'target' | 'criteria'>): string | null {
  if (draft.intent !== options.intent) return 'The local runner supports repository review only.';
  if (!draft.target || !options.targets.some(target => target.toLowerCase() === draft.target?.toLowerCase())) {
    return options.targets.length ? 'Choose a configured repository: ' + options.targets.slice(0, 8).join(', ') + '.'
      : 'No repositories are configured for this project.';
  }
  if (!draft.criteria.length || draft.criteria.some(criterion => !options.criteria.includes(criterion))
    || (draft.criteria.includes('tests_pass') && draft.criteria.length !== 1)) {
    return 'Use a supported criterion: ' + options.criteria.slice(0, 8).join(', ') + '. Use tests_pass by itself if offered.';
  }
  return null;
}

export function actionReviewLabel(action: { action_id: string; state: string }, similarCount: number, position: number) {
  return 'Review exact action · ' + (similarCount > 1 ? (position + 1) + ' · ' : '') + action.state;
}

export function openQuestion(q: Question) {
  return q.state === 'OPEN' && Date.parse(q.expires_at) > Date.now();
}
function pageAfter(key: 'after' | 'cursor', value?: string) {
  return value === undefined ? '' : '&' + key + '=' + encodeURIComponent(value);
}
function scoped(collection: string, id: string, p: string, suffix = ''): string {
  return '/' + collection + '/' + encodeURIComponent(id) + suffix + '?project_id=' + encodeURIComponent(p);
}

export function available(a: Action, choice: Decision): boolean {
  return a.policy_version !== null && a.outcome === 'NEEDS_APPROVAL'
    && Date.parse(a.expires_at) > Date.now()
    && (choice === 'revoke' ? a.state === 'APPROVED' : a.state === 'NEEDS_APPROVAL');
}

// A revoke stops later sends but never one that had already started, so say which it was.
export function decisionMessage(result: { state: string; effect_state?: RevokeEffect }): string {
  switch (result.effect_state) {
    case 'NOT_STARTED': return 'Approval revoked before any send started.';
    case 'FAILED': return 'Approval revoked. An earlier send failed with no effect, and no new send will start.';
    case 'EXECUTING': return 'Approval revoked, but the send had already started; check the receipt.';
    case 'SUCCEEDED': return 'Approval revoked, but the send had already finished; check the receipt.';
    case 'UNKNOWN': return 'Approval revoked, but whether the send took effect is not known yet; check the receipt.';
    default: return 'Server decision: ' + result.state + '. Execution remains separate.';
  }
}

// Revoke is withheld only when a valid receipt proves that the action already succeeded.
export function reviewChoices(a: Action, receipt: Receipt | null): Decision[] {
  return (['approve', 'decline', 'revoke'] as const).filter(choice => available(a, choice)
    && !(choice === 'revoke' && receipt?.state === 'SUCCEEDED'));
}

function samePreview(a: Action, b: Action): boolean {
  return a.action.action_id === b.action.action_id
    && a.action.schema_version === b.action.schema_version
    && a.action.goal_id === b.action.goal_id && a.action.task_id === b.action.task_id
    && a.action.plan_revision === b.action.plan_revision && a.reason === b.reason
    && Object.keys(a.action.payload).length === Object.keys(b.action.payload).length
    && Object.entries(a.action.payload).every(([key, value]) => value === b.action.payload[key])
    && a.action.project_id === b.action.project_id
    && a.action.actor_scope_id === b.action.actor_scope_id
    && a.action_hash === b.action_hash && a.version === b.version
    && a.policy_version === b.policy_version && a.expires_at === b.expires_at
    && a.state === b.state && a.outcome === b.outcome;
}
