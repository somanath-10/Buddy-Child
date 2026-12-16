import type { components } from './schema';

export type Run = components['schemas']['RunView'];
export type RunDetail = components['schemas']['RunDetail'];
export type Approval = components['schemas']['ApprovalView'];
export type CreateRun = components['schemas']['CreateRun'];
export type Patch = components['schemas']['PatchView'];

let sessionToken = '';
export function setSessionToken(value: string) {
  sessionToken = value.trim();
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api/v1${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${sessionToken}`,
      ...options.headers,
    },
  });
  const body = await response.json();
  if (!response.ok) {
    const detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail);
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return body as T;
}

export const api = {
  runs: () => request<Run[]>('/runs'),
  run: (id: string) => request<RunDetail>(`/runs/${encodeURIComponent(id)}`),
  create: (body: CreateRun) =>
    request<Run>('/runs', { method: 'POST', body: JSON.stringify(body) }),
  cancel: (id: string) => request(`/runs/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
  apply: (id: string) => request(`/runs/${encodeURIComponent(id)}/apply`, { method: 'POST' }),
  patch: (id: string) => request<Patch>(`/runs/${encodeURIComponent(id)}/patch`),
  preview: (id: string) =>
    request<Record<string, unknown>>(`/runs/${encodeURIComponent(id)}/request-preview`),
  decide: (item: Approval, decision: 'approve' | 'deny') =>
    request<Approval>(`/approvals/${encodeURIComponent(item.id)}/decision`, {
      method: 'POST',
      body: JSON.stringify({ challenge: item.challenge, decision }),
    }),
};
