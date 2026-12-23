// Scoped values are checked against Buddy's P12 OpenAPI (P08/P10 shapes retained).
export type Project = { id: string; name: string };
export type Page<T> = { items: T[]; next_cursor: string | null };
export type Intent = "review_repository" | "explain" | "clarify";
export type GoalCommitOptions = { project_id: string; intent: "review_repository"; targets: string[]; criteria: string[] };
export type DraftFields = {
  intent: Intent; target: string | null; criteria: string[]; constraints: { deploy: false };
  ambiguities: string[]; confidence: number | null;
};
export type Draft = DraftFields & {
  id: string; project_id: string; actor_id: string; version: number;
  status: "DRAFT" | "CLARIFY" | "COMMITTED"; source_ref: string | null;
  source_suggestion_id: string | null; owner_message_id: string | null;
};
export type Goal = {
  id: string; project_id: string; actor_id: string; draft_id: string; draft_version: number;
  draft_digest: string; source_suggestion_id: string | null; source_ref: string | null;
  intent: Intent; target: string | null; criteria: string[]; constraints: { deploy: false };
  status: string; version: number; created_at: string;
};
export type Workflow = {
  goal_id: string; workflow_key: string; status: string; version: number;
  plan_revision: number | null; plan_hash: string | null; task_states: Record<string, number>;
  updated_at: string;
};
export type PlannedTask = {
  task_id: string; capability_id: string; task_type: string; required: boolean;
  depends_on: string[]; strategy_proposal: string; timeout_seconds: number;
};
export type Plan = { items: PlannedTask[]; plan_revision: number | null; plan_hash: string | null };
export type TimelineTask = {
  task_id: string; status: string; required: boolean; attempt_count: number; last_attempt_at: string | null;
};
export type Timeline = { goal_id: string; plan_revision: number | null; items: TimelineTask[] };
export type InboxItem = {
  id: string; project_id: string; channel: string; provider: string; trust: string; status: string;
  version: number; received_at: string; attachment_count: number; source_revision: number;
};
export type Suggestion = {
  id: string; inbox_id: string; source_ref: string; source_version: number; summary: string;
  intent: Intent; status: "SUGGESTED" | "ACCEPTED" | "DISMISSED"; version: number;
  trust: "untrusted_data";
};
export type Question = {
  schema_version: 2; question_id: string; project_id: string; goal_id: string;
  task_id: string | null; plan_revision: number; kind: "choice" | "clarification" | "evidence_review";
  question_text_ref: string; choice_ids: string[]; expires_at: string;
  state: "OPEN" | "ANSWERED" | "DECLINED" | "EXPIRED" | "CANCELLED";
  version: number; decision_digest: string;
};
export type QuestionReply = { kind: "decline" } | { kind: "reaffirm" } | { kind: "choice"; choice: string };
type AnswerReceipt = { question_id: string; answer_id: string; state: "ANSWERED" | "DECLINED" };
export type ActionState = "NEEDS_APPROVAL" | "APPROVED" | "DENIED" | "REVOKED" | "EXPIRED" | "INVALIDATED" | "ALLOWED_INTERNAL";
type GitTarget = { installation_id: string; repository_id: string; base_sha: string };
export type ActionPayload =
  | { operation: "fake_publish"; target_id: string; artifact_sha256: string }
  | (GitTarget & { operation: "github.publish_branch"; commit_sha: string; branch: string; artifact_sha256: string })
  | (GitTarget & { operation: "github.create_pull_request"; head_branch: string; head_sha: string; base_branch: "main"; title: string; body: string });
export type Action = {
  schema_version: 2; action_id: string; goal_id: string; task_id: string; project_id: string;
  actor_scope_id: string; plan_revision: number; payload: ActionPayload;
};
export type ActionPreview = {
  action: Action; action_hash: string; state: ActionState; version: number; policy_version: number | null;
  expires_at: string; outcome: "NEEDS_APPROVAL" | "DENY" | "ALLOW"; reason: string;
};
export type ActionSummary = { action_id: string; action_hash: string; state: ActionState; version: number; plan_revision: number };
export type ActionDecision = "approve" | "decline" | "revoke";
const DECISION_STATES = { approve: "APPROVED", decline: "DENIED", revoke: "REVOKED" } as const;
// What the send had done when a revoke was accepted. Only a revoke reply carries it.
export type RevokeEffect = "NOT_STARTED" | "EXECUTING" | "SUCCEEDED" | "FAILED" | "UNKNOWN";
const REVOKE_EFFECTS = new Set<unknown>(["NOT_STARTED", "EXECUTING", "SUCCEEDED", "FAILED", "UNKNOWN"]);
export type DecisionReceipt = {
  approval_id: string; action_id: string; state: (typeof DECISION_STATES)[ActionDecision]; version: number;
  effect_state?: RevokeEffect;
};
export type ActionReceipt = {
  action_id: string; action_hash: string;
  state: "NOT_STARTED" | "RESERVED" | "EXECUTING" | "SUCCEEDED" | "FAILED_DEFINITE" | "UNKNOWN" | "RECONCILING" | "MANUAL_REVIEW";
  receipt_digest: string | null; attempt_no: number | null; updated_at: string | null;
};
const RELEASE_STATES = ["UNAVAILABLE", "WAITING", "AVAILABLE", "AUTHORIZED", "RELEASED"] as const;
// Frees a stuck target only. It never approves a send or says what the effect was.
export type TargetRelease = {
  action_id: string; action_hash: string; state: (typeof RELEASE_STATES)[number];
  attempt_no: number | null; available_at: string | null; expires_at: string | null;
};
export type Artifact = {
  artifact_id: string; project_id: string; sha256: string; revision: number; size_bytes: number;
  content_type: string; catalog: string; encryption_mode: string; retained_until: string;
  links: { role: string; link_type: string; artifact_id: string; subject_id: string }[];
};
export type Verification = {
  goal_id: string; status: string;
  outcomes: { outcome_id: string; task_id: string; label: string; reused_artifact: boolean; learning_eligible: boolean; verified_at: string; evidence_refs: string[] }[];
  receipts: { action_id: string; operation: string; action_hash: string; receipt_digest: string; artifact_id: string; revision: number }[];
};
export type Observation = {
  context_id: string; as_of: string; actual_strategy_id: string; actual_outcome_id: string;
  actual_label: string; status: string; observed_at: string | null; latency_ms: number | null;
  snapshot_available_at: string | null; timing: string; prospective_eligible: boolean;
  advice: { learner_version?: string; abstain?: boolean; reason?: string; ranked?: { strategy_id: string; posterior_mean: number; trials: number }[] } | null;
};
export type Learning = { goal_id: string; status: string; observations: Observation[] };
type Channel = "in_app" | "phone_push" | "messaging";
export type Notification = {
  schema_version: 2; notification_id: string; project_id: string; owner_recipient_ref: string;
  subject_kind: "owner_question" | "action_approval" | "completion" | "failure" | "progress";
  subject_ref: string; subject_version: number;
  template_id: "owner_question" | "action_approval" | "goal_completed" | "goal_failed" | "goal_progress";
  priority: "P0" | "P1" | "P2"; channels: Channel[]; goal_id: string; goal_status: string;
  created_at: string; read_at: string | null;
  deliveries: {
    channel: Channel; state: "PENDING" | "DISPATCHING" | "SENT" | "READ" | "RETRY_WAIT" | "FAILED";
    attempts: number; error_code: "OFFLINE" | "STALE_RECIPIENT" | "STALE_SUBJECT" | "EXHAUSTED" | null;
    updated_at: string;
  }[];
};
export type Audit = { id: string; goal_id: string; event: string; result: string; occurred_at: string };

export class ApiError extends Error {
  constructor(public readonly status: number, public readonly code: string, message?: string,
    public readonly retryAfterMs?: number) {
    super(message || code);
    this.name = "ApiError";
  }
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const DIGEST = /^[0-9a-f]{64}$/;
const JSON_LIMIT = 512 * 1024;
const ARTIFACT_LIMIT = 256 * 1024;
const segment = (value: string) => {
  if (!UUID.test(value)) throw new ApiError(400, "INVALID_LINK");
  return value;
};
function scoped(path: string, project: string, extra: Record<string, string | number | undefined> = {}) {
  const params = new URLSearchParams({ project_id: segment(project) });
  for (const [key, value] of Object.entries(extra)) if (value !== undefined) params.set(key, String(value));
  return path + "?" + params.toString();
}
function page(cursor?: string) {
  return { limit: 20, cursor: cursor === undefined ? undefined : segment(cursor) };
}
function freshKey() {
  return crypto.randomUUID();
}
function plainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
// This is only a client-side integrity check. The server authorizes, pins policy,
// and revalidates the current action before committing any owner decision.
const ACTION_STATES = new Set<unknown>(["NEEDS_APPROVAL", "APPROVED", "DENIED", "REVOKED", "EXPIRED", "INVALIDATED", "ALLOWED_INTERNAL"]);
const EXECUTION_STATES = new Set<unknown>(["NOT_STARTED", "RESERVED", "EXECUTING", "SUCCEEDED", "FAILED_DEFINITE", "UNKNOWN", "RECONCILING", "MANUAL_REVIEW"]);
const ACTION_REF = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$/;
const GIT_SHA = /^[0-9a-f]{40}$/;
const GIT_BRANCH = /^buddy\/[0-9a-f]{32}\/r[1-3]$/;
const matches = (value: unknown, pattern: RegExp): value is string => typeof value === "string" && pattern.test(value);
const sameId = (value: unknown, expected: string) => matches(value, UUID) && value.toLowerCase() === expected.toLowerCase();
const integerBetween = (value: unknown, max: number) =>
  typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= max;

function zonedTimestamp(value: unknown): boolean {
  if (!matches(value, /^(?!0000)\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/)
    || !Number.isFinite(Date.parse(value))) return false;
  // Some JS engines normalize invalid calendar dates such as February 31.
  const date = value.slice(0, 10);
  return new Date(date + "T00:00:00Z").toISOString().startsWith(date);
}

function validGoalCommitOptions(value: unknown, project: string): value is GoalCommitOptions {
  return plainObject(value) && Object.keys(value).length === 4 && sameId(value.project_id, project)
    && value.intent === "review_repository" && Array.isArray(value.targets) && value.targets.length <= 100
    && value.targets.every(target => matches(target, /^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/))
    && Array.isArray(value.criteria) && value.criteria.length <= 32
    && value.criteria.every(criterion => typeof criterion === "string" && criterion.length > 0 && criterion.length <= 480);
}

export function goalCommitIssue(options: GoalCommitOptions, draft: Pick<Draft, "intent" | "target" | "criteria">): string | null {
  if (draft.intent !== options.intent) return "The local runner supports repository review only.";
  if (!draft.target || !options.targets.some(target => target.toLowerCase() === draft.target?.toLowerCase())) {
    return options.targets.length ? "Choose a configured repository: " + options.targets.slice(0, 8).join(", ") + "."
      : "No repositories are configured for this project.";
  }
  if (!draft.criteria.length || draft.criteria.some(criterion => !options.criteria.includes(criterion))
    || (draft.criteria.includes("tests_pass") && draft.criteria.length !== 1)) {
    return "Use a supported criterion: " + options.criteria.slice(0, 8).join(", ") + ". Use tests_pass by itself if offered.";
  }
  return null;
}

const QUESTION_STATES = new Set<unknown>(["OPEN", "ANSWERED", "DECLINED", "EXPIRED", "CANCELLED"]);

function validQuestion(value: unknown, project: string, id?: string, goal?: string): value is Question {
  if (!plainObject(value) || Object.keys(value).length !== 13 || value.schema_version !== 2
    || !matches(value.question_id, UUID) || (id !== undefined && !sameId(value.question_id, id))
    || !sameId(value.project_id, project) || !matches(value.goal_id, UUID)
    || (goal !== undefined && !sameId(value.goal_id, goal))
    || (value.task_id !== null && !matches(value.task_id, ACTION_REF))
    || !integerBetween(value.plan_revision, 3) || !matches(value.question_text_ref, ACTION_REF)
    || !Array.isArray(value.choice_ids) || value.choice_ids.length > 10
    || !value.choice_ids.every(choice => matches(choice, ACTION_REF))
    || new Set(value.choice_ids).size !== value.choice_ids.length
    || !zonedTimestamp(value.expires_at) || !QUESTION_STATES.has(value.state)
    || !integerBetween(value.version, 10000) || !matches(value.decision_digest, DIGEST)) return false;
  return value.kind === "clarification" ? value.choice_ids.length === 0
    : (value.kind === "choice" || value.kind === "evidence_review") && value.choice_ids.length > 0;
}

function sameQuestion(shown: Question, current: Question): boolean {
  return shown.question_id === current.question_id && shown.project_id === current.project_id
    && shown.goal_id === current.goal_id && shown.task_id === current.task_id
    && shown.plan_revision === current.plan_revision && shown.kind === current.kind
    && shown.question_text_ref === current.question_text_ref && shown.expires_at === current.expires_at
    && shown.version === current.version && shown.decision_digest === current.decision_digest
    && shown.choice_ids.length === current.choice_ids.length
    && shown.choice_ids.every((choice, index) => choice === current.choice_ids[index]);
}

function confirmedQuestionReceipt(value: unknown, id: string, expected: AnswerReceipt["state"]): value is AnswerReceipt {
  return plainObject(value) && Object.keys(value).length === 3 && sameId(value.question_id, id)
    && matches(value.answer_id, UUID) && value.state === expected;
}

function validActionPayload(value: unknown): boolean {
  if (!plainObject(value)) return false;
  const count = Object.keys(value).length;
  if (value.operation === "fake_publish") {
    return count === 3 && matches(value.target_id, ACTION_REF) && matches(value.artifact_sha256, DIGEST);
  }
  if (!matches(value.installation_id, ACTION_REF) || !matches(value.repository_id, ACTION_REF)
    || !matches(value.base_sha, GIT_SHA)) return false;
  if (value.operation === "github.publish_branch") {
    return count === 7 && matches(value.commit_sha, GIT_SHA) && matches(value.branch, GIT_BRANCH)
      && matches(value.artifact_sha256, DIGEST);
  }
  return value.operation === "github.create_pull_request" && count === 9
    && matches(value.head_branch, GIT_BRANCH) && matches(value.head_sha, GIT_SHA)
    && value.base_branch === "main" && matches(value.title, /^[A-Za-z0-9 :;._-]{1,200}$/)
    && matches(value.body, /^[A-Za-z0-9 :;._-]{0,512}$/);
}

function validActionPreview(value: unknown, project: string, id: string): value is ActionPreview {
  if (!plainObject(value) || Object.keys(value).length !== 8 || !plainObject(value.action)) return false;
  const action = value.action;
  return Object.keys(action).length === 8 && action.schema_version === 2 && sameId(action.action_id, id)
    && sameId(action.project_id, project) && matches(action.actor_scope_id, UUID)
    && matches(action.goal_id, UUID) && matches(action.task_id, ACTION_REF) && integerBetween(action.plan_revision, 3)
    && validActionPayload(action.payload) && matches(value.action_hash, DIGEST) && ACTION_STATES.has(value.state)
    && integerBetween(value.version, 10000) && (value.policy_version === null || integerBetween(value.policy_version, 10000))
    && zonedTimestamp(value.expires_at) && matches(value.reason, /^[a-z][a-z0-9_]{0,99}$/)
    && (value.outcome === "NEEDS_APPROVAL" || value.outcome === "DENY" || value.outcome === "ALLOW");
}

async function matchesActionHash(preview: ActionPreview): Promise<boolean> {
  // The pinned server encoding in buddy.policy.canonical is compact JSON with
  // sorted ASCII property names. The validated shape has only ASCII strings and small integers.
  const canonical = JSON.stringify(preview.action, (_, value: unknown) => plainObject(value)
    ? Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]]))
    : value);
  try {
    const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical));
    return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, "0")).join("") === preview.action_hash;
  } catch {
    return false;
  }
}

function validExecutionReceipt(value: unknown, id: string): value is ActionReceipt {
  if (!plainObject(value) || Object.keys(value).length !== 6 || !sameId(value.action_id, id)
    || !matches(value.action_hash, DIGEST) || !EXECUTION_STATES.has(value.state)) return false;
  if (value.state === "NOT_STARTED") {
    return value.receipt_digest === null && value.attempt_no === null && value.updated_at === null;
  }
  return integerBetween(value.attempt_no, 3) && zonedTimestamp(value.updated_at)
    && (value.state === "SUCCEEDED" ? matches(value.receipt_digest, DIGEST) : value.receipt_digest === null);
}

function validRelease(value: unknown, id: string): value is TargetRelease {
  return plainObject(value) && Object.keys(value).length === 6 && sameId(value.action_id, id)
    && matches(value.action_hash, DIGEST) && RELEASE_STATES.some(state => state === value.state)
    && (value.attempt_no === null ? value.state === "UNAVAILABLE" : integerBetween(value.attempt_no, 3))
    && [value.available_at, value.expires_at].every(time => time === null || zonedTimestamp(time));
}

function isDecisionReceipt(value: unknown, id: string, approvalId: string, state: DecisionReceipt["state"], version: number): value is DecisionReceipt {
  const revoke = state === "REVOKED";
  return plainObject(value) && Object.keys(value).length === (revoke ? 5 : 4) && sameId(value.action_id, id)
    && sameId(value.approval_id, approvalId) && value.state === state && value.version === version
    && (!revoke || REVOKE_EFFECTS.has(value.effect_state));
}
async function boundedBytes(response: Response, limit: number): Promise<Uint8Array<ArrayBuffer>> {
  const length = response.headers.get("Content-Length");
  if (length && (Number(length) > limit || !/^\d{1,10}$/.test(length))) {
    await response.body?.cancel();
    throw new ApiError(502, "RESPONSE_TOO_LARGE");
  }
  const reader = response.body?.getReader();
  if (!reader) return new Uint8Array(0);
  const buffer = new Uint8Array(limit);
  let size = 0;
  try {
    for (;;) {
      const part = await reader.read();
      if (part.done) break;
      if (size + part.value.length > limit) {
        await reader.cancel();
        throw new ApiError(502, "RESPONSE_TOO_LARGE");
      }
      buffer.set(part.value, size);
      size += part.value.length;
    }
  } finally {
    reader.releaseLock();
  }
  return buffer.subarray(0, size);
}
function readJson(raw: Uint8Array): unknown {
  try { return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(raw)); }
  catch { throw new ApiError(502, "INVALID_RESPONSE"); }
}
type RequestOptions = { method?: "POST" | "PATCH"; body?: object; key?: string; signal?: AbortSignal; status?: number; urgent?: boolean };

export class OwnerApi {
  #token: string | null;
  readonly #session = new AbortController();
  #readRetryAfter = 0;

  constructor(token: string, private readonly onIdentityDenied?: (session: OwnerApi) => void) {
    // A short-lived owner bearer is one credential; no issuer or service secret is accepted.
    if (!/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(token) || token.length > 4096) {
      throw new ApiError(400, "INVALID_OWNER_TOKEN");
    }
    this.#token = token;
  }

  endSession() {
    this.#token = null;
    this.#session.abort();
  }

  #expireSession(signal?: AbortSignal) {
    if (this.#token === null || signal?.aborted) return;
    this.endSession();
    this.onIdentityDenied?.(this);
  }

  async #response(path: string, options: RequestOptions): Promise<Response> {
    if (this.#token === null) throw new ApiError(401, "OWNER_SESSION_ENDED");
    const method = options.method ?? "GET";
    // Background reads wait out a rate limit. The few reads that re-check a decision the owner just
    // confirmed still go to the server, which applies its own limit.
    const wait = this.#readRetryAfter - performance.now();
    if (method === "GET" && !options.urgent && wait > 0) throw new ApiError(429, "READ_COOLDOWN", undefined, wait);
    const headers: Record<string, string> = { Authorization: "Bearer " + this.#token, Accept: "application/json, application/octet-stream" };
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    if (options.key !== undefined) headers["Idempotency-Key"] = options.key;
    let response: Response;
    try {
      const deadline = AbortSignal.timeout(8000);
      const signals = [this.#session.signal, deadline];
      if (options.signal) signals.push(options.signal);
      const signal = AbortSignal.any(signals);
      response = await fetch("/api/v1" + path, {
        method, headers, body: options.body === undefined ? undefined : JSON.stringify(options.body),
        signal, cache: "no-store", credentials: "omit", redirect: "error", referrerPolicy: "no-referrer",
      });
    } catch (error) {
      if (this.#session.signal.aborted) throw new ApiError(401, "OWNER_SESSION_ENDED");
      if (options.signal?.aborted) throw error;
      throw new ApiError(0, "NETWORK_UNCERTAIN");
    }
    if (!response.ok) {
      if (response.status === 401) {
        this.#expireSession(options.signal);
        // The status is enough; do not wait for or trust an error body.
        void response.body?.cancel().catch(() => {});
        throw new ApiError(401, "IDENTITY_DENIED");
      }
      if (response.status === 429 && method === "GET") {
        const retry = response.headers.get("Retry-After");
        // Both fixture gateways use delta-seconds. Bound unreadable or
        // unsupported values, and never shorten a current cool-down.
        const seconds = retry && /^[0-9]{1,4}$/.test(retry)
          ? Math.max(1, Math.min(120, Number(retry))) : 60;
        this.#readRetryAfter = Math.max(this.#readRetryAfter, performance.now() + seconds * 1000);
      }
      let code = "REQUEST_FAILED";
      try {
        const obj = readJson(await boundedBytes(response, 4096));
        if (plainObject(obj) && typeof obj.code === "string" && /^[A-Z][A-Z0-9_]{0,63}$/.test(obj.code)) code = obj.code;
      } catch { /* Never reflect a response body into the interface. */ }
      const mime = response.headers.get("Content-Type")?.split(";", 1)[0].trim().toLowerCase();
      if (response.status === 403 && code === "IDENTITY_DENIED" && mime === "application/json") this.#expireSession(options.signal);
      throw new ApiError(response.status, code, undefined, response.status === 429 && method === "GET"
        ? Math.max(0, this.#readRetryAfter - performance.now()) : undefined);
    }
    return response;
  }

  async #json<T>(path: string, options: RequestOptions = {}): Promise<T> {
    const response = await this.#response(path, options);
    if (options.status !== undefined && response.status !== options.status) {
      void response.body?.cancel().catch(() => {});
      throw new ApiError(502, "INVALID_RESPONSE");
    }
    if (response.status === 204) return undefined as T;
    const mime = response.headers.get("Content-Type")?.split(";", 1)[0].trim().toLowerCase();
    if (mime !== "application/json") {
      void response.body?.cancel().catch(() => {});
      throw new ApiError(502, "INVALID_RESPONSE");
    }
    try {
      return readJson(await boundedBytes(response, JSON_LIMIT)) as T;
    } catch (error) {
      if (error instanceof ApiError || options.signal?.aborted) throw error;
      throw new ApiError(0, "NETWORK_UNCERTAIN");
    }
  }

  me(signal?: AbortSignal, urgent = false) { return this.#json<{ actor_id: string }>("/me", { signal, urgent }); }
  projects(cursor?: string, signal?: AbortSignal) {
    const params = new URLSearchParams({ limit: "20" });
    if (cursor !== undefined) params.set("cursor", segment(cursor));
    return this.#json<Page<Project>>("/projects?" + params.toString(), { signal });
  }
  inbox(project: string, cursor?: string, signal?: AbortSignal) {
    return this.#json<Page<InboxItem>>(scoped("/inbox", project, page(cursor)), { signal });
  }
  suggestions(project: string, inboxId: string, signal?: AbortSignal) {
    return this.#json<{ items: Suggestion[] }>(scoped("/inbox/" + segment(inboxId) + "/suggestions", project), { signal });
  }
  suggest(project: string, item: InboxItem) {
    return this.#json<Suggestion>(scoped("/inbox/" + segment(item.id) + "/suggestions", project), {
      method: "POST", body: { expected_version: item.version },
    });
  }
  decideSuggestion(project: string, suggestion: Suggestion, decision: "accept" | "dismiss", key: string) {
    return this.#json<{ draft_id?: string; status?: "DISMISSED" }>(scoped("/suggestions/" + segment(suggestion.id) + "/decision", project), {
      method: "POST", key, body: { decision, expected_version: suggestion.version },
    });
  }
  createDraft(project: string, ownerWords: string, key: string) {
    return this.#json<Draft>("/intent-drafts", { method: "POST", key, body: { project_id: segment(project), owner_words: ownerWords } });
  }
  draft(project: string, id: string, signal?: AbortSignal) {
    return this.#json<Draft>(scoped("/intent-drafts/" + segment(id), project), { signal });
  }
  editDraft(project: string, id: string, expectedVersion: number, fields: DraftFields) {
    return this.#json<Draft>(scoped("/intent-drafts/" + segment(id), project), {
      method: "PATCH", body: { ...fields, expected_version: expectedVersion },
    });
  }
  commit(project: string, draft: Draft, key: string) {
    return this.#json<{ goal_id: string }>("/goals", {
      method: "POST", key, body: { project_id: segment(project), draft_id: segment(draft.id), expected_version: draft.version },
    });
  }
  async goalCommitOptions(project: string, signal?: AbortSignal): Promise<GoalCommitOptions> {
    const value = await this.#json<unknown>(scoped("/goal-commit-options", project), { signal });
    if (!validGoalCommitOptions(value, project)) throw new ApiError(502, "INVALID_RESPONSE");
    return value;
  }
  goals(project: string, cursor?: string, signal?: AbortSignal) {
    return this.#json<Page<Goal>>(scoped("/goals", project, page(cursor)), { signal });
  }
  goal(project: string, id: string, signal?: AbortSignal, urgent = false) {
    return this.#json<Goal>(scoped("/goals/" + segment(id), project), { signal, urgent });
  }
  workflow(project: string, id: string, signal?: AbortSignal) {
    return this.#json<Workflow>(scoped("/goals/" + segment(id) + "/workflow", project), { signal });
  }
  tasks(project: string, id: string, signal?: AbortSignal) {
    return this.#json<Plan>(scoped("/goals/" + segment(id) + "/tasks", project), { signal });
  }
  timeline(project: string, id: string, signal?: AbortSignal) {
    return this.#json<Timeline>(scoped("/goals/" + segment(id) + "/timeline", project), { signal });
  }
  cancel(project: string, id: string, version: number) {
    return this.#json<{ goal_id: string; status: string; version: number }>(scoped("/goals/" + segment(id) + "/cancel", project), {
      method: "POST", body: { expected_version: version },
    });
  }
  async questions(project: string, goal: string, signal?: AbortSignal): Promise<{ items: Question[] }> {
    const value = await this.#json<unknown>(scoped("/goals/" + segment(goal) + "/questions", project), { signal });
    if (!plainObject(value) || Object.keys(value).length !== 1 || !Array.isArray(value.items) || value.items.length > 3
      || !value.items.every(item => validQuestion(item, project, undefined, goal))
      || new Set(value.items.map(item => item.question_id.toLowerCase())).size !== value.items.length) {
      throw new ApiError(502, "QUESTION_PREVIEW_UNVERIFIED");
    }
    return { items: value.items };
  }
  async question(project: string, id: string, signal?: AbortSignal, urgent = false): Promise<Question> {
    const value = await this.#json<unknown>(scoped("/questions/" + segment(id), project), { signal, urgent });
    if (!validQuestion(value, project, id)) throw new ApiError(502, "QUESTION_PREVIEW_UNVERIFIED");
    return value;
  }
  async answer(project: string, id: string, shown: Question, reply: QuestionReply, key: string): Promise<AnswerReceipt> {
    const changed = () => new ApiError(409, "QUESTION_SCOPE_CHANGED");
    if (!validQuestion(shown, project, id) || shown.state !== "OPEN") throw changed();
    const current = await this.question(project, id, undefined, true);
    if (current.state !== "OPEN" || !sameQuestion(shown, current)) throw changed();

    let answer: object;
    if (reply.kind === "decline") answer = { response_kind: "decline" };
    else if (reply.kind === "reaffirm" && current.kind === "clarification") {
      const goal = await this.goal(project, current.goal_id, undefined, true);
      if (!plainObject(goal) || !sameId(goal.id, current.goal_id) || !sameId(goal.project_id, project)
        || !matches(goal.draft_id, UUID)) throw changed();
      answer = { response_kind: "answer", answer_ref: "draft:" + goal.draft_id };
    } else if (reply.kind === "choice" && current.choice_ids.includes(reply.choice)) {
      answer = { response_kind: "choice", choice_id: reply.choice };
    } else throw changed();
    if (Date.parse(current.expires_at) <= Date.now()) throw new ApiError(410, "QUESTION_EXPIRED");

    let receipt: unknown;
    try {
      receipt = await this.#json<unknown>(scoped("/questions/" + segment(id) + "/answer", project), {
        method: "POST", key, status: 202,
        body: { schema_version: 2, decision_digest: current.decision_digest, expected_version: current.version, ...answer },
      });
    } catch (error) {
      if (error instanceof ApiError && error.status === 502 && ["INVALID_RESPONSE", "RESPONSE_TOO_LARGE"].includes(error.code)) {
        throw new ApiError(502, "QUESTION_ANSWER_UNCONFIRMED");
      }
      throw error;
    }
    if (!confirmedQuestionReceipt(receipt, id, reply.kind === "decline" ? "DECLINED" : "ANSWERED")) {
      throw new ApiError(502, "QUESTION_ANSWER_UNCONFIRMED");
    }
    return receipt;
  }
  actions(project: string, goal: string, signal?: AbortSignal) {
    return this.#json<{ items: ActionSummary[] }>(scoped("/goals/" + segment(goal) + "/actions", project), { signal });
  }
  async action(project: string, id: string, signal?: AbortSignal, urgent = false): Promise<ActionPreview> {
    const preview = await this.#json<unknown>(scoped("/actions/" + segment(id), project), { signal, urgent });
    if (!validActionPreview(preview, project, id) || !await matchesActionHash(preview)) {
      throw new ApiError(502, "ACTION_PREVIEW_UNVERIFIED");
    }
    return preview;
  }
  async actionReceipt(project: string, id: string, signal?: AbortSignal): Promise<ActionReceipt> {
    const receipt = await this.#json<unknown>(scoped("/actions/" + segment(id) + "/receipt", project), { signal });
    if (!validExecutionReceipt(receipt, id)) throw new ApiError(502, "ACTION_RECEIPT_UNVERIFIED");
    return receipt;
  }
  async decideAction(project: string, preview: ActionPreview, decision: ActionDecision, key: string, approvalId: string): Promise<DecisionReceipt> {
    const actionId = preview?.action?.action_id;
    if (typeof actionId !== "string" || !validActionPreview(preview, project, actionId) || !await matchesActionHash(preview)
      || !Object.hasOwn(DECISION_STATES, decision) || preview.policy_version === null || preview.outcome !== "NEEDS_APPROVAL"
      || preview.version >= 10000) {
      throw new ApiError(409, "ACTION_SCOPE_CHANGED");
    }
    const port = decision === "revoke" ? "/revoke" : "/approval";
    let receipt: unknown;
    try {
      receipt = await this.#json<unknown>(scoped("/actions/" + segment(actionId) + port, project), {
        method: "POST", key, body: {
          schema_version: 2, approval_id: segment(approvalId), action_id: actionId, action_hash: preview.action_hash,
          project_id: project, actor_scope_id: preview.action.actor_scope_id, policy_version: preview.policy_version,
          expected_version: preview.version, expires_at: preview.expires_at, decision,
        },
      });
    } catch (error) {
      if (error instanceof ApiError && error.status === 502 && ["INVALID_RESPONSE", "RESPONSE_TOO_LARGE"].includes(error.code)) {
        throw new ApiError(502, "ACTION_DECISION_UNCONFIRMED");
      }
      throw error;
    }
    if (!isDecisionReceipt(receipt, actionId, approvalId, DECISION_STATES[decision], preview.version + 1)) {
      throw new ApiError(502, "ACTION_DECISION_UNCONFIRMED");
    }
    return receipt;
  }
  async targetRelease(project: string, id: string, signal?: AbortSignal): Promise<TargetRelease> {
    const value = await this.#json<unknown>(scoped("/actions/" + segment(id) + "/release", project), { signal });
    if (!validRelease(value, id)) throw new ApiError(502, "TARGET_RELEASE_UNCONFIRMED");
    return value;
  }
  async releaseTarget(project: string, preview: ActionPreview, shown: TargetRelease, key: string, releaseId: string): Promise<TargetRelease> {
    const id = preview.action.action_id;
    if (shown.state !== "AVAILABLE" || !sameId(shown.action_id, id) || shown.action_hash !== preview.action_hash
      || preview.action.project_id !== project) throw new ApiError(409, "ACTION_SCOPE_CHANGED");
    let value: unknown;
    try {
      value = await this.#json<unknown>(scoped("/actions/" + segment(id) + "/release", project), {
        method: "POST", key, body: {
          schema_version: 2, release_id: segment(releaseId), action_id: id, action_hash: shown.action_hash,
          project_id: project, actor_scope_id: preview.action.actor_scope_id, attempt_no: shown.attempt_no,
          confirmation: "checked_target_manually",
        },
      });
    } catch (error) {
      if (error instanceof ApiError && error.status === 502) throw new ApiError(502, "TARGET_RELEASE_UNCONFIRMED");
      throw error;
    }
    if (!validRelease(value, id) || value.action_hash !== shown.action_hash || value.attempt_no !== shown.attempt_no
      || !["AUTHORIZED", "RELEASED"].includes(value.state)) throw new ApiError(502, "TARGET_RELEASE_UNCONFIRMED");
    return value;
  }
  artifacts(project: string, goal: string, signal?: AbortSignal) {
    return this.#json<string[]>(scoped("/goals/" + segment(goal) + "/artifacts", project), { signal });
  }
  artifact(project: string, id: string, signal?: AbortSignal) {
    return this.#json<Artifact>(scoped("/artifacts/" + segment(id), project), { signal });
  }
  async artifactText(project: string, artifact: Artifact, signal?: AbortSignal) {
    if (artifact.project_id !== project || artifact.size_bytes > ARTIFACT_LIMIT || !DIGEST.test(artifact.sha256)) {
      throw new ApiError(409, "ARTIFACT_SCOPE_CHANGED");
    }
    const path = scoped("/artifacts/" + segment(artifact.artifact_id) + "/download", project);
    const response = await this.#response(path, { signal });
    const bytes = await boundedBytes(response, ARTIFACT_LIMIT);
    const digest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), (b) => b.toString(16).padStart(2, "0")).join("");
    if (digest !== artifact.sha256 || bytes.length !== artifact.size_bytes) throw new ApiError(502, "ARTIFACT_PROOF_MISMATCH");
    try { return new TextDecoder("utf-8", { fatal: true }).decode(bytes); }
    catch { throw new ApiError(415, "ARTIFACT_NOT_TEXT"); }
  }
  verification(project: string, id: string, signal?: AbortSignal) {
    return this.#json<Verification>(scoped("/goals/" + segment(id) + "/verification", project), { signal });
  }
  learning(project: string, id: string, signal?: AbortSignal) {
    return this.#json<Learning>(scoped("/goals/" + segment(id) + "/learning-summary", project), { signal });
  }
  notifications(project: string, cursor?: string, signal?: AbortSignal) {
    return this.#json<Page<Notification>>(scoped("/notifications", project, { limit: 20, after: cursor && segment(cursor) }), { signal });
  }
  readNotification(project: string, id: string, signal?: AbortSignal) {
    return this.#json<Notification>(scoped("/notifications/" + segment(id) + "/read", project), { method: "POST", signal });
  }
  audit(project: string, cursor?: string, signal?: AbortSignal) {
    return this.#json<Page<Audit>>(scoped("/audit", project, { limit: 20, after: cursor && segment(cursor) }), { signal });
  }
}
export { freshKey };
