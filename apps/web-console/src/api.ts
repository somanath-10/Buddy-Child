// Scoped values are checked against Buddy's P12 OpenAPI (P08/P10 shapes retained).
export type Project = { id: string; name: string };
export type Page<T> = { items: T[]; next_cursor: string | null };
export type Intent = "review_repository" | "explain" | "clarify";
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
export type QuestionAnswer =
  | { response_kind: "choice"; choice_id: string }
  | { response_kind: "answer"; answer_ref: string }
  | { response_kind: "decline" };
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
export type ActionReceipt = {
  action_id: string; action_hash: string;
  state: "NOT_STARTED" | "RESERVED" | "EXECUTING" | "SUCCEEDED" | "FAILED_DEFINITE" | "UNKNOWN" | "RECONCILING" | "MANUAL_REVIEW";
  receipt_digest: string | null; attempt_no: number | null; updated_at: string | null;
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
  constructor(public readonly status: number, public readonly code: string, message?: string) {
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
type RequestOptions = { method?: "POST" | "PATCH"; body?: object; key?: string; signal?: AbortSignal };

export class OwnerApi {
  #token: string | null;
  readonly #session = new AbortController();

  constructor(token: string) {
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

  async #response(path: string, options: RequestOptions): Promise<Response> {
    if (this.#token === null) throw new ApiError(401, "OWNER_SESSION_ENDED");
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
        method: options.method ?? "GET", headers, body: options.body === undefined ? undefined : JSON.stringify(options.body),
        signal, cache: "no-store", credentials: "omit", redirect: "error", referrerPolicy: "no-referrer",
      });
    } catch (error) {
      if (this.#session.signal.aborted) throw new ApiError(401, "OWNER_SESSION_ENDED");
      if (options.signal?.aborted) throw error;
      throw new ApiError(0, "NETWORK_UNCERTAIN");
    }
    if (!response.ok) {
      let code = "REQUEST_FAILED";
      try {
        const obj = readJson(await boundedBytes(response, 4096));
        if (plainObject(obj) && typeof obj.code === "string" && /^[A-Z][A-Z0-9_]{0,63}$/.test(obj.code)) code = obj.code;
      } catch { /* Never reflect a response body into the interface. */ }
      throw new ApiError(response.status, code);
    }
    return response;
  }

  async #json<T>(path: string, options: RequestOptions = {}): Promise<T> {
    const response = await this.#response(path, options);
    if (response.status === 204) return undefined as T;
    if (!response.headers.get("Content-Type")?.startsWith("application/json")) throw new ApiError(502, "INVALID_RESPONSE");
    try {
      return readJson(await boundedBytes(response, JSON_LIMIT)) as T;
    } catch (error) {
      if (error instanceof ApiError || options.signal?.aborted) throw error;
      throw new ApiError(0, "NETWORK_UNCERTAIN");
    }
  }

  me(signal?: AbortSignal) { return this.#json<{ actor_id: string }>("/me", { signal }); }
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
  createDraft(project: string, ownerWords: string) {
    return this.#json<Draft>("/intent-drafts", { method: "POST", body: { project_id: segment(project), owner_words: ownerWords } });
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
  goals(project: string, cursor?: string, signal?: AbortSignal) {
    return this.#json<Page<Goal>>(scoped("/goals", project, page(cursor)), { signal });
  }
  goal(project: string, id: string, signal?: AbortSignal) {
    return this.#json<Goal>(scoped("/goals/" + segment(id), project), { signal });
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
  questions(project: string, goal: string, signal?: AbortSignal) {
    return this.#json<{ items: Question[] }>(scoped("/goals/" + segment(goal) + "/questions", project), { signal });
  }
  question(project: string, id: string, signal?: AbortSignal) {
    return this.#json<Question>(scoped("/questions/" + segment(id), project), { signal });
  }
  answer(project: string, question: Question, answer: QuestionAnswer, key: string) {
    if (question.project_id !== project || !DIGEST.test(question.decision_digest)) throw new ApiError(409, "QUESTION_SCOPE_CHANGED");
    return this.#json<{ question_id: string; state: "ANSWERED" | "DECLINED"; version: number }>(
      scoped("/questions/" + segment(question.question_id) + "/answer", project), {
        method: "POST", key, body: { schema_version: 2, decision_digest: question.decision_digest, expected_version: question.version, ...answer },
      },
    );
  }
  actions(project: string, goal: string, signal?: AbortSignal) {
    return this.#json<{ items: ActionSummary[] }>(scoped("/goals/" + segment(goal) + "/actions", project), { signal });
  }
  action(project: string, id: string, signal?: AbortSignal) {
    return this.#json<ActionPreview>(scoped("/actions/" + segment(id), project), { signal });
  }
  actionReceipt(project: string, id: string, signal?: AbortSignal) {
    return this.#json<ActionReceipt>(scoped("/actions/" + segment(id) + "/receipt", project), { signal });
  }
  decideAction(project: string, preview: ActionPreview, decision: ActionDecision, key: string, approvalId: string) {
    const action = preview.action;
    if (action.project_id !== project || action.schema_version !== 2 || !DIGEST.test(preview.action_hash)
      || preview.policy_version === null || preview.outcome !== "NEEDS_APPROVAL") {
      throw new ApiError(409, "ACTION_SCOPE_CHANGED");
    }
    const port = decision === "revoke" ? "/revoke" : "/approval";
    return this.#json<{ approval_id: string; action_id: string; state: ActionState; version: number }>(
      scoped("/actions/" + segment(action.action_id) + port, project), {
        method: "POST", key, body: {
          schema_version: 2, approval_id: segment(approvalId), action_id: action.action_id, action_hash: preview.action_hash,
          project_id: project, actor_scope_id: action.actor_scope_id, policy_version: preview.policy_version,
          expected_version: preview.version, expires_at: preview.expires_at, decision,
        },
      },
    );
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
