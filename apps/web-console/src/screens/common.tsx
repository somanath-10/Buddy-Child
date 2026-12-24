import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { ReactNode, Ref } from "react";
import type { OwnerApi, Project } from "../api";
import { relativeTime, timeLeft, viewState } from "../logic";
import { errorText } from "../messages";
import type { Navigate } from "../navigation";
import { useNow, type Resource } from "./resource";

export type Screen = { api: OwnerApi; project: Project; navigate: Navigate };

export const statusWords: Record<string, string> = {
  COMMITTED: "Committed", COMPLETED: "Completed", WAITING_OWNER: "Waiting for owner", NEEDS_APPROVAL: "Needs approval",
  CANCEL_REQUESTED: "Cancel requested", REQUIRES_REVIEW: "Requires review", UNCERTAIN: "Uncertain", UNKNOWN: "Unknown",
  FAILED_DEFINITE: "Failed with no verified effect", NOT_STARTED: "Not started", MANUAL_REVIEW: "Manual review",
};
export function human(value: string) {
  return statusWords[value] ?? value.replace(/[_-]+/g, " ").toLowerCase().replace(/^./, (c) => c.toUpperCase());
}
export function stamp(value: string | null | undefined) {
  if (!value) return "–";
  const date = new Date(value);
  return Number.isFinite(date.valueOf()) ? date.toLocaleString() : "Unavailable";
}

// The exact time is always one hover or long press away.
export function Time({ value }: { value: string | null | undefined }) {
  const now = useNow();
  if (!value) return <>–</>;
  return <time dateTime={value} title={stamp(value)}>{relativeTime(value, now) || stamp(value)}</time>;
}
export function TimeLeft({ expires }: { expires: string }) {
  const { text, urgent } = timeLeft(expires, useNow());
  return <time className="time-left" data-urgent={urgent} dateTime={expires} title={stamp(expires)}>{text}</time>;
}
export function CopyButton({ value, name }: { value: string; name: string }) {
  const [state, setState] = useState<"" | "Copied" | "Could not copy">("");
  useEffect(() => {
    if (!state) return;
    const id = window.setTimeout(() => setState(""), 2000);
    return () => window.clearTimeout(id);
  }, [state]);
  return <button type="button" className="btn btn-quiet copy" aria-label={"Copy " + name} onClick={() => {
    navigator.clipboard.writeText(value).then(() => setState("Copied"), () => setState("Could not copy"));
  }}><span role="status">{state || "Copy"}</span></button>;
}

export function ErrorNotice({ error, refresh }: { error: unknown; refresh?: () => void }) {
  if (!error) return null;
  return <div className="notice notice-risk" role="alert"><p>{errorText(error)}</p>
    {refresh && <button className="btn" onClick={refresh}>Refresh from server</button>}</div>;
}

export function Empty({ children }: { children: ReactNode }) { return <p className="empty">{children}</p>; }
export function Loading() { return <p role="status" className="empty">Loading from the server…</p>; }

export function Status({ value }: { value: string }) {
  const tone = ["FAILED", "FAILED_DEFINITE", "DENIED", "REVOKED", "EXPIRED"].includes(value) ? "risk"
    : ["WAITING_OWNER", "NEEDS_APPROVAL", "UNKNOWN", "UNCERTAIN", "RECONCILING", "REQUIRES_REVIEW", "PARTIAL"].includes(value) ? "wait"
      : ["COMPLETED", "SUCCEEDED", "APPROVED", "ANSWERED"].includes(value) ? "ok" : "neutral";
  return <span className={"status status-" + tone} data-state={value}>{human(value)}</span>;
}
export function Heading({ title, summary, children }: { title: string; summary: ReactNode; children?: ReactNode }) {
  return <header className="screen-head"><div><h1>{title}</h1><p>{summary}</p></div>{children && <div className="actions">{children}</div>}</header>;
}

// One place decides between loading, unavailable, empty and loaded, so a failed read never claims there is nothing.
export function Listing<T>({ resource, items, empty, children }: {
  resource: Resource<T>; items: (data: T) => readonly unknown[]; empty: string; children: (data: T) => ReactNode;
}) {
  const state = viewState(resource, items);
  if (state === "loading") return <Loading />;
  if (state === "unavailable") return <Empty>This list could not be loaded.</Empty>;
  return state === "empty" ? <Empty>{empty}</Empty> : <>{children(resource.data as T)}</>;
}

// Opening a confirmation replaces its trigger, which would drop keyboard focus to the page.
export function useConfirmFocus(open: string | undefined) {
  const panel = useRef<HTMLDivElement>(null);
  const triggers = useRef(new Map<string, HTMLButtonElement>());
  const shown = useRef<string | undefined>(undefined);
  useLayoutEffect(() => {
    const previous = shown.current;
    shown.current = open;
    if (open) {
      if (open !== previous) panel.current?.focus();
      return;
    }
    const lost = () => !document.activeElement || document.activeElement === document.body;
    // Never take focus from somewhere the owner has since moved it.
    if (!previous || !lost()) return;
    triggers.current.get(previous)?.focus();
    if (lost()) document.getElementById("desk-main")?.focus({ preventScroll: true });
  }, [open]);
  return {
    panel,
    trigger: (name: string) => (node: HTMLButtonElement | null) => {
      if (node) triggers.current.set(name, node); else triggers.current.delete(name);
    },
  };
}
export function ConfirmPanel({ panel, prompt, children }: { panel: Ref<HTMLDivElement>; prompt: ReactNode; children: ReactNode }) {
  const id = useId();
  // Focusing a labelled group makes assistive technology announce the prompt.
  return <div className="notice" role="group" aria-labelledby={id} tabIndex={-1} ref={panel} data-testid="confirm-panel">
    <p id={id}>{prompt}</p>{children}</div>;
}
