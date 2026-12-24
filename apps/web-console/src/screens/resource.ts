import { useEffect, useRef, useState } from "react";
import { ApiError, freshKey } from "../api";

export type Resource<T> = { key: string; data?: T; error?: unknown; loading: boolean };
// `epoch` re-reads the same record in place; a new `key` is a different record and drops the old data.
type ReadOptions = { poll?: number; epoch?: string; enabled?: boolean };

export function useResource<T>(
  key: string, loader: (signal: AbortSignal) => Promise<T>, { poll = 0, epoch = "", enabled = true }: ReadOptions = {},
) {
  const read = useRef(loader);
  read.current = loader;
  const [version, setVersion] = useState(0);
  const [state, setState] = useState<Resource<T>>({ key, loading: true });
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    let pending: AbortController | undefined;
    let resume: number | undefined;
    async function load() {
      if (pending || !alive) return;
      const run = new AbortController();
      pending = run;
      setState((old) => ({ ...(old.key === key ? old : { key }), loading: true, error: undefined }));
      try {
        const data = await read.current(run.signal);
        if (alive && !run.signal.aborted) setState({ key, data, loading: false });
      } catch (error) {
        if (alive && !run.signal.aborted) {
          const denied = error instanceof ApiError && [401, 403, 404].includes(error.status);
          setState((old) => ({ ...(old.key === key && !denied ? old : { key }), error, loading: false }));
          // One read once the gateway's cool-down ends, so a decision does not stay hidden behind it.
          if (!poll && error instanceof ApiError && error.status === 429) {
            window.clearTimeout(resume);
            resume = window.setTimeout(() => void load(), error.retryAfterMs ?? 60_000);
          }
        }
      } finally { if (pending === run) pending = undefined; }
    }
    function whenVisible() { if (document.visibilityState === "visible" && navigator.onLine) void load(); }
    void load();
    const interval = poll ? window.setInterval(whenVisible, poll) : undefined;
    if (poll) document.addEventListener("visibilitychange", whenVisible);
    window.addEventListener("online", whenVisible);
    return () => {
      alive = false;
      pending?.abort();
      window.clearTimeout(resume);
      if (interval !== undefined) window.clearInterval(interval);
      document.removeEventListener("visibilitychange", whenVisible);
      window.removeEventListener("online", whenVisible);
    };
  }, [key, version, poll, epoch, enabled]);
  return { ...(state.key === key ? state : { key, loading: true }), refresh: () => setVersion((n) => n + 1) };
}

export type Ticket = { key: string; ownerEvent: string };
export function useMutation() {
  const active = useRef(false);
  const ticket = useRef<{ scope: string; value: Ticket } | undefined>(undefined);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  function clear() { setError(undefined); }
  function resetTicket() { ticket.current = undefined; clear(); }
  async function run<T>(
    scope: string, work: (attempt: Ticket) => Promise<T>, done: (value: T) => void,
    settled?: (error: unknown) => void, keepTicket?: (error: ApiError) => boolean,
  ) {
    if (active.current) return;
    active.current = true;
    setBusy(true);
    setError(undefined);
    if (ticket.current?.scope !== scope) ticket.current = { scope, value: { key: freshKey(), ownerEvent: freshKey() } };
    try {
      const value = await work(ticket.current.value);
      ticket.current = undefined;
      if (mounted.current) done(value);
    } catch (err) {
      if (mounted.current) setError(err);
      // If a network result is ambiguous, only a deliberate retry of the exact same version retains the keys.
      if (!(err instanceof ApiError) || (err.status !== 0 && !keepTicket?.(err))) ticket.current = undefined;
      if (mounted.current) settled?.(err);
    } finally {
      active.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  return { busy, error, clear, resetTicket, run };
}

export function useDeadline(expires?: string) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!expires) return;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [expires]);
  const deadline = expires ? Date.parse(expires) : NaN;
  return !Number.isFinite(deadline) || deadline <= now;
}

// One shared clock, so every "5 minutes ago" on the page moves together.
const clocks = new Set<(now: number) => void>();
let clock: number | undefined;
export function useNow() {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    clocks.add(setNow);
    clock ??= window.setInterval(() => { const time = Date.now(); for (const tell of clocks) tell(time); }, 10_000);
    return () => {
      clocks.delete(setNow);
      if (!clocks.size) { window.clearInterval(clock); clock = undefined; }
    };
  }, []);
  return now;
}
