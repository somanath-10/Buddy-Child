// Validate data before it reaches a native view or an owner decision.
import type { Action, Decision, Draft, Goal, GoalCommitOptions, Identity, Notice, Page, Project, Question, Receipt, RevokeEffect } from './api';

type Obj = Record<string, unknown>;
export type Guard<T> = (v: unknown) => v is T;
const obj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);
const exact = (v: Obj, keys: string) => {
  const fields = keys.split(' ');
  return Object.keys(v).length === fields.length && fields.every(k => Object.prototype.hasOwnProperty.call(v, k));
};
const match = (v: unknown, re: RegExp) => typeof v === 'string' && re.test(v);
const uuid = (v: unknown) => match(v, /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/);
const digest = (v: unknown) => match(v, /^[\da-f]{64}$/);
const ref = (v: unknown) => match(v, /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$/);
const text = (v: unknown, max: number) => typeof v === 'string' && v.length > 0 && v.length <= max;
const int = (v: unknown, lo = 1, hi = 1_000_000) =>
  typeof v === 'number' && Number.isSafeInteger(v) && lo <= v && v <= hi;
const date = (v: unknown) => typeof v === 'string'
  && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)$/.test(v)
  && Number.isFinite(Date.parse(v));
const oneOf = (v: unknown, options: string) => typeof v === 'string' && options.split(' ').includes(v);
const strings = (v: unknown) => Array.isArray(v) && v.length <= 8 && v.every(s => text(s, 480));
const intentFields = (v: Obj) => oneOf(v.intent, 'review_repository explain clarify')
  && (v.target === null || match(v.target, /^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/))
  && obj(v.constraints) && v.constraints.deploy === false && strings(v.criteria);
const actionState = (v: unknown) => oneOf(v, 'NEEDS_APPROVAL APPROVED DENIED REVOKED EXPIRED INVALIDATED ALLOWED_INTERNAL');
const version = (v: unknown) => int(v, 1, 10_000);
const status = (v: unknown) => match(v, /^[A-Z_]{1,40}$/);

export const identity: Guard<Identity> = (v): v is Identity => obj(v) && uuid(v.actor_id);
export const project: Guard<Project> = (v): v is Project => obj(v) && uuid(v.id) && text(v.name, 512);
export const page = <T>(item: Guard<T>, max = 100, pageable = true): Guard<Page<T>> =>
  (v): v is Page<T> => obj(v) && Array.isArray(v.items) && v.items.length <= max && v.items.every(item)
    && (pageable ? (v.next_cursor === null || uuid(v.next_cursor)) : v.next_cursor === undefined);
export const goal = (p: string, id?: string): Guard<Goal> => (v): v is Goal =>
  obj(v) && uuid(v.id) && (id === undefined || id === v.id) && v.project_id === p
  && uuid(v.draft_id) && status(v.status) && int(v.version) && date(v.created_at) && intentFields(v);
export const goalCommitOptions = (p: string): Guard<GoalCommitOptions> => (v): v is GoalCommitOptions =>
  obj(v) && exact(v, 'project_id intent targets criteria') && v.project_id === p && v.intent === 'review_repository'
  && Array.isArray(v.targets) && v.targets.length <= 100 && v.targets.every(target => match(target, /^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/))
  && Array.isArray(v.criteria) && v.criteria.length <= 32 && v.criteria.every(criterion => text(criterion, 480));
export const draft = (p: string, id?: string, expected?: number): Guard<Draft> => (v): v is Draft =>
  obj(v) && uuid(v.id) && (id === undefined || id === v.id) && (expected === undefined || expected === v.version)
  && v.project_id === p && oneOf(v.status, 'DRAFT CLARIFY COMMITTED')
  && int(v.version) && strings(v.ambiguities) && intentFields(v);
export const question = (p: string, goal: string, id?: string): Guard<Question> => (v): v is Question =>
  obj(v) && exact(v, 'schema_version question_id project_id goal_id task_id plan_revision kind question_text_ref choice_ids expires_at state version decision_digest')
  && v.schema_version === 2 && uuid(v.question_id) && (id === undefined || id === v.question_id)
  && v.project_id === p && v.goal_id === goal && (v.task_id === null || ref(v.task_id))
  && int(v.plan_revision, 1, 3) && oneOf(v.kind, 'choice clarification evidence_review') && ref(v.question_text_ref)
  && Array.isArray(v.choice_ids) && v.choice_ids.length <= 10 && v.choice_ids.every(ref)
  && new Set(v.choice_ids).size === v.choice_ids.length && (v.kind === 'clarification') === (v.choice_ids.length === 0)
  && date(v.expires_at) && oneOf(v.state, 'OPEN ANSWERED DECLINED EXPIRED CANCELLED') && version(v.version) && digest(v.decision_digest);
export const answerReceipt = (id: string, declining: boolean): Guard<{ question_id: string; answer_id: string; state: string }> =>
  (v): v is { question_id: string; answer_id: string; state: string } =>
    obj(v) && exact(v, 'question_id answer_id state') && v.question_id === id && uuid(v.answer_id)
    && v.state === (declining ? 'DECLINED' : 'ANSWERED');
export const committed: Guard<{ goal_id: string }> = (v): v is { goal_id: string } =>
  obj(v) && uuid(v.goal_id);
export const cancelled = (id: string): Guard<{ status: string }> => (v): v is { status: string } =>
  obj(v) && v.goal_id === id && v.status === 'CANCEL_REQUESTED' && int(v.version);

const sha = (v: unknown) => match(v, /^[\da-f]{40}$/);
const branch = (v: unknown) => match(v, /^buddy\/[\da-f]{32}\/r[1-3]$/);
function payload(v: unknown): boolean {
  if (!obj(v)) return false;
  if (v.operation === 'fake_publish') return exact(v, 'operation target_id artifact_sha256')
    && ref(v.target_id) && digest(v.artifact_sha256);
  if (!ref(v.installation_id) || !ref(v.repository_id) || !sha(v.base_sha)) return false;
  if (v.operation === 'github.publish_branch') return exact(v, 'operation installation_id repository_id base_sha commit_sha branch artifact_sha256')
    && sha(v.commit_sha) && branch(v.branch) && digest(v.artifact_sha256);
  return v.operation === 'github.create_pull_request'
    && exact(v, 'operation installation_id repository_id base_sha head_branch head_sha base_branch title body')
    && branch(v.head_branch) && sha(v.head_sha) && v.base_branch === 'main'
    && match(v.title, /^[A-Za-z0-9 :;._-]{1,200}$/) && match(v.body, /^[A-Za-z0-9 :;._-]{0,512}$/);
}
export const actionSummary: Guard<{ action_id: string; state: string }> = (v): v is { action_id: string; state: string } =>
  obj(v) && uuid(v.action_id) && actionState(v.state) && digest(v.action_hash) && version(v.version) && int(v.plan_revision, 1, 3);
export const action = (p: string, id: string): Guard<Action> => (v): v is Action => {
  if (!obj(v) || !exact(v, 'action action_hash state version policy_version expires_at outcome reason') || !obj(v.action)) return false;
  const a = v.action;
  return exact(a, 'schema_version action_id goal_id task_id project_id actor_scope_id plan_revision payload')
    && a.schema_version === 2 && uuid(a.action_id) && a.action_id === id && a.project_id === p && uuid(a.project_id)
    && uuid(a.actor_scope_id) && uuid(a.goal_id) && ref(a.task_id) && int(a.plan_revision, 1, 3) && payload(a.payload)
    && digest(v.action_hash) && version(v.version) && (v.policy_version === null || version(v.policy_version))
    && actionState(v.state) && oneOf(v.outcome, 'NEEDS_APPROVAL DENY ALLOW') && date(v.expires_at)
    && match(v.reason, /^[a-z][a-z0-9_]{0,99}$/);
};
export const receipt = (id: string, hash: string): Guard<Receipt> => (v): v is Receipt => obj(v) && v.action_id === id
  && v.action_hash === hash && oneOf(v.state, 'NOT_STARTED RESERVED EXECUTING SUCCEEDED FAILED_DEFINITE UNKNOWN RECONCILING MANUAL_REVIEW')
  && (v.state === 'SUCCEEDED' ? digest(v.receipt_digest) : v.receipt_digest === null)
  && (v.state === 'NOT_STARTED' ? v.updated_at === null && v.attempt_no === null
    : date(v.updated_at) && int(v.attempt_no, 1, 3));
const resultStates = { approve: 'APPROVED', decline: 'DENIED', revoke: 'REVOKED' } as const;
// A revoke also says whether the send had already started when it was accepted.
export const decisionReceipt = (id: string, approval: string, choice: Decision, expected: number):
  Guard<{ state: string; effect_state?: RevokeEffect }> =>
  (v): v is { state: string; effect_state?: RevokeEffect } => obj(v)
    && exact(v, 'action_id approval_id state version' + (choice === 'revoke' ? ' effect_state' : ''))
    && v.action_id === id && v.approval_id === approval && v.state === resultStates[choice] && v.version === expected + 1
    && (choice !== 'revoke' || oneOf(v.effect_state, 'NOT_STARTED EXECUTING SUCCEEDED FAILED UNKNOWN'));
const noticeKinds = {
  owner_question: 'owner_question', action_approval: 'action_approval',
  goal_completed: 'completion', goal_failed: 'failure', goal_progress: 'progress',
} as const;
export const notice = (p: string, id?: string): Guard<Notice> => (v): v is Notice =>
  obj(v) && v.schema_version === 2 && v.project_id === p && uuid(v.notification_id) && (id === undefined || v.notification_id === id)
  && typeof v.template_id === 'string' && Object.prototype.hasOwnProperty.call(noticeKinds, v.template_id)
  && v.subject_kind === noticeKinds[v.template_id as keyof typeof noticeKinds] && uuid(v.subject_ref)
  && oneOf(v.priority, 'P0 P1 P2') && uuid(v.goal_id) && status(v.goal_status) && (v.read_at === null || date(v.read_at))
  && Array.isArray(v.deliveries) && v.deliveries.length <= 3 && v.deliveries.every(d => obj(d)
    && oneOf(d.channel, 'in_app phone_push messaging') && oneOf(d.state, 'PENDING DISPATCHING SENT READ RETRY_WAIT FAILED')
    && int(d.attempts, 0, 100) && (d.error_code === null || oneOf(d.error_code, 'OFFLINE STALE_RECIPIENT STALE_SUBJECT EXHAUSTED')));

// Expo's streaming transport is required: never fall back to an unbounded text()/json().
export async function boundedJson(response: Response, limit: number): Promise<unknown> {
  const mime = response.headers.get('content-type')?.split(';', 1)[0].trim().toLowerCase();
  const declared = response.headers.get('content-length');
  if (mime !== 'application/json' || (declared !== null && (!/^\d{1,10}$/.test(declared) || Number(declared) > limit))) {
    throw new Error('Invalid response headers');
  }
  const reader = response.body?.getReader();
  if (!reader) throw new Error('Missing response stream');
  try {
    const bytes = new Uint8Array(limit);
    let used = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value.byteLength > limit - used) throw new Error('Invalid response size');
      bytes.set(value, used);
      used += value.byteLength;
    }
    return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, used)));
  } finally { reader.releaseLock(); }
}
