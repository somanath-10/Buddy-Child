// When to read the open goal again, and when a shown deadline needs a new render.
const TERMINAL = new Set(['COMPLETED', 'FAILED', 'PARTIAL', 'CANCELLED', 'DENIED', 'REQUIRES_REVIEW']);
export const canCancel = (status: string) => !TERMINAL.has(status) && status !== 'CANCEL_REQUESTED';

export function shouldWatchGoal({ foreground, busy, deciding, status }: {
  foreground: boolean; busy: boolean; deciding: boolean; status?: string;
}): boolean {
  return foreground && !busy && !deciding && status !== undefined && !TERMINAL.has(status);
}

// Three reads per turn must stay well inside the gateway's per-owner limit. Failures back off.
export const watchDelay = (failures: number) => Math.min(15_000 * 2 ** Math.min(failures, 3), 60_000);

// Native timers cannot hold longer delays, so a distant deadline is checked in steps.
export function expiryDelay(expiresAt: string, now: number): number | null {
  const remaining = Date.parse(expiresAt) - now;
  return remaining > 0 ? Math.min(remaining + 1, 2_000_000_000) : null;
}
