import { useCallback, useEffect, useRef, useState } from "react";
import type { OwnerApi } from "../api";
import { openPrompts, promptWaiting, promptsToCheck, type Prompt } from "../logic";
import { useNow, useResource } from "./resource";

type Known = Omit<Prompt, "item"> & { at: number };
export type Attention = {
  prompts: Prompt[]; loaded: boolean; loading: boolean; error?: unknown; refresh: () => void; recheck: () => void;
};

// Notifications say a decision was asked for. The decision's own record says whether it still waits.
export function useAttention(api: OwnerApi, project: string | undefined): Attention {
  const key = project ?? "";
  const feed = useResource(key, (signal) => api.notifications(key, undefined, signal), { poll: 10_000, enabled: Boolean(project) });
  const known = useRef(new Map<string, Known>());
  const reads = useRef<number[]>([]);
  const [round, setRound] = useState(0);
  const [, show] = useState(0);
  const now = useNow();
  const recheck = useCallback(() => {
    for (const entry of known.current.values()) entry.at = -Infinity;
    reads.current = []; // Opening the desk is the owner asking, so it may check again at once.
    setRound((old) => old + 1);
  }, []);
  useEffect(() => { known.current.clear(); reads.current = []; }, [api, key]);
  useEffect(() => {
    if (!feed.data) return;
    const run = new AbortController();
    const now = performance.now();
    const unsettled = openPrompts(feed.data.items).filter((item) => {
      const entry = known.current.get(item.subject_ref);
      return !(entry?.question && entry.question.state !== "OPEN")
        && !(entry?.action && !["NEEDS_APPROVAL", "APPROVED"].includes(entry.action.state));
    });
    const due = promptsToCheck(unsettled, (id) => known.current.get(id)?.at, reads.current, now);
    reads.current = [...reads.current.filter((at) => now - at < 60_000), ...due.map(() => now)];
    for (const item of due) {
      const held = known.current.get(item.subject_ref);
      const read = item.subject_kind === "owner_question"
        ? api.question(key, item.subject_ref, run.signal).then((question) => ({ question }))
        : api.action(key, item.subject_ref, run.signal).then((action) => ({ action }));
      // A failed read proves nothing, so the prompt stays listed and is tried again in a minute.
      void read.catch(() => ({ question: held?.question, action: held?.action })).then((detail) => {
        if (run.signal.aborted) return;
        known.current.set(item.subject_ref, { ...detail, at: performance.now() });
        show((old) => old + 1);
      });
    }
    return () => run.abort();
  }, [api, key, feed.data, round]);
  const prompts = openPrompts(feed.data?.items ?? [])
    .map((item): Prompt => ({ item, question: known.current.get(item.subject_ref)?.question, action: known.current.get(item.subject_ref)?.action }))
    .filter((prompt) => promptWaiting(prompt, now));
  return { prompts, loaded: feed.data !== undefined, loading: feed.loading, error: feed.error, refresh: feed.refresh, recheck };
}
