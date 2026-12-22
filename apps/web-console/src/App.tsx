import { useEffect, useRef, useState, type FormEvent, type MouseEvent, type ReactNode } from "react";
import { ApiError, OwnerApi, type Project } from "./api";
import { parseRoute, routeHref, type Navigate, type OwnerRoute } from "./navigation";
import { OwnerScreens } from "./screens";
import Notifications from "./Notifications";

type Session = { api: OwnerApi; projects: Project[]; cursor: string | null };
type Glyph = "grid" | "plus" | "goals" | "inbox" | "bell" | "settings" | "log-out" | "arrow" | "lock";

const paths: Record<Glyph, ReactNode> = {
  grid: <path d="M3.5 3.5h6.7v6.7H3.5zm10.3 0h6.7v6.7h-6.7zM3.5 13.8h6.7v6.7H3.5zm10.3 0h6.7v6.7h-6.7z" />,
  plus: <path d="M12 5v14M5 12h14" />,
  goals: <><circle cx="12" cy="12" r="8.5" /><circle cx="12" cy="12" r="4.5" /><path d="M12 12l6.5-6.5" /></>,
  inbox: <path d="M3.5 13 6 5h12l2.5 8v6.5h-17zM3.5 13h5l1.5 2.5h4l1.5-2.5h5" />,
  bell: <path d="M5.5 10a6.5 6.5 0 0 1 13 0v4l1.5 3H4l1.5-3zM10 20h4" />,
  settings: <><circle cx="12" cy="12" r="3" /><path d="M12 2.8v2.4m0 13.6v2.4m9.2-9.2h-2.4m-13.6 0H2.8m15.7-6.5-1.7 1.7m-9.6 9.6-1.7 1.7m13 0-1.7-1.7m-9.6-9.6L5.5 5.5" /><circle cx="12" cy="12" r="6.8" /></>,
  "log-out": <path d="M10 4H4v16h6m5-12 4 4-4 4m-7-4h11" />,
  arrow: <path d="M4 12h15m-6-6 6 6-6 6" />,
  lock: <><rect x="5" y="10" width="14" height="10" rx="2" /><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 4v2" /></>,
};

function Icon({ kind }: { kind: Glyph }) {
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[kind]}</svg>;
}

function Brand() {
  return <span className="brand">
    <svg className="brand-mark" viewBox="0 0 38 38" fill="none" aria-hidden="true">
      <rect width="38" height="38" rx="11" fill="currentColor" />
      <path d="M8 20h8l3-7 3 13 3-6h5" stroke="#101d35" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
    <span>Buddy<small>Signal Desk</small></span>
  </span>;
}

function Circuit() {
  return <div className="signal-art" aria-hidden="true">
    <svg viewBox="0 0 540 232" fill="none" className="signal-lines">
      <defs>
        <pattern id="signal-grid" width="24" height="24" patternUnits="userSpaceOnUse"><path d="M24 0H0V24" stroke="#abd0ff" strokeOpacity=".12" /></pattern>
      </defs>
      <path fill="url(#signal-grid)" d="M0 0H540V232H0z" />
      <path d="M22 70h97l35 47h224l43-54h97M22 163h98l33-46m363 47h-101l-36-47" stroke="#7395bc" strokeOpacity=".55" />
      <path pathLength="1" className="signal-route" d="M22 70h97l35 47h224l43-54h97" stroke="#91ddff" strokeWidth="2" />
      <path d="M162 117h54l15-25 21 49 21-56 20 45 12-13h52" stroke="#a5dcff" strokeWidth="1.8" />
      <g fill="#162747" stroke="#9edfff" strokeWidth="1.7">
        <circle cx="22" cy="70" r="4" /><circle cx="518" cy="63" r="4" /><circle cx="22" cy="163" r="4" /><circle cx="516" cy="164" r="4" />
      </g>
      <path d="M14 14h15m-15 0v15m512-15h-15m15 0v15M14 218h15m-15 0v-15m512 15h-15m15 0v-15" stroke="#90b7e0" />
    </svg>
    <div className="signal-labels mono"><span>01 / DRAFT</span><span>02 / DECIDE</span><span>03 / VERIFY</span></div>
  </div>;
}

function SignIn({ onConnected, onIdentityDenied, expired }: {
  onConnected: (session: Session) => void; onIdentityDenied: (api: OwnerApi) => void; expired: boolean;
}) {
  const [token, setToken] = useState("");
  const [error, setError] = useState(expired ? "Your owner session ended. Sign in again." : "");
  const [pending, setPending] = useState(false);
  const request = useRef<AbortController | null>(null);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => { if (expired) input.current?.focus(); }, [expired]);

  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const bearer = token.trim();
    if (request.current || !bearer) return;
    const controller = new AbortController();
    request.current = controller;
    setError("");
    setPending(true);
    try {
      const api = new OwnerApi(bearer, onIdentityDenied);
      await api.me(controller.signal);
      const page = await api.projects(undefined, controller.signal);
      if (!controller.signal.aborted) {
        setToken("");
        onConnected({ api, projects: page.items, cursor: page.next_cursor });
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(err instanceof ApiError && (err.status === 401 || err.code === "IDENTITY_DENIED" || err.code === "INVALID_OWNER_TOKEN")
          ? "Token not accepted. Generate a new local owner token and try again."
          : "Could not connect to the local gateway. Check that it is running and try again.");
      }
    } finally {
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }

  return <main className="entry">
    <div className="entry-console">
      <div className="entry-intro">
        <Brand />
        <div className="entry-story">
          <p className="eyebrow">THE OWNER CONSOLE</p>
          <h1>Stay in control.</h1>
          <p>Draft a goal, answer what blocks it, and see the evidence before Buddy takes a protected action.</p>
          <Circuit />
        </div>
        <p className="entry-foot mono"><span className="status-dot" /> LOCAL FIXTURE <span>/</span> NO LIVE INTEGRATIONS</p>
      </div>
      <div className="entry-form">
        <p className="eyebrow entry-lock"><Icon kind="lock" /> OWNER ACCESS</p>
        <h2>Sign in to Buddy</h2>
        <p>Enter a short-lived owner token from your local Buddy setup. It stays in this tab’s memory.</p>
        <form onSubmit={connect} aria-busy={pending}>
          <label htmlFor="owner-token">Owner access token</label>
          <input id="owner-token" ref={input} type="password" autoComplete="off" spellCheck={false} required maxLength={4096}
            value={token} onChange={event => setToken(event.target.value)} aria-describedby={error ? "signin-error" : "token-hint"} />
          {error && <p className="notice notice-risk" id="signin-error" role="alert">{error}</p>}
          <button type="submit" className="btn btn-primary entrance-action" disabled={pending || !token.trim()}>
            {pending ? "Checking token…" : "Sign in"} <Icon kind="arrow" />
          </button>
        </form>
        <p className="entry-hint" id="token-hint">Use an owner access token, not a signing key or service credential.</p>
      </div>
    </div>
  </main>;
}

const links: { route: OwnerRoute; label: string; icon: Glyph }[] = [
  { route: { page: "desk" }, label: "Desk", icon: "grid" },
  { route: { page: "draft" }, label: "New draft", icon: "plus" },
  { route: { page: "goals" }, label: "Goals", icon: "goals" },
  { route: { page: "inbox" }, label: "Inbox", icon: "inbox" },
  { route: { page: "notifications" }, label: "Notifications", icon: "bell" },
  { route: { page: "settings" }, label: "Settings", icon: "settings" },
];
const title: Record<OwnerRoute["page"], string> = {
  desk: "Desk", draft: "Draft", goals: "Goals", goal: "Goal detail", inbox: "Inbox",
  question: "Owner question", approval: "Protected approval", notifications: "Notifications", settings: "Settings",
};

function Shell({ session, onSignOut }: { session: Session; onSignOut: () => void }) {
  const [projectPage, setProjectPage] = useState({ projects: session.projects, cursor: session.cursor });
  const [projectId, setProjectId] = useState(session.projects[0]?.id ?? "");
  const [route, setRoute] = useState(() => parseRoute(window.location.hash));
  const [more, setMore] = useState<"idle" | "loading" | "error">("idle");
  const main = useRef<HTMLElement>(null);
  const read = useRef<AbortController | null>(null);
  const moveFocus = useRef(false);
  const project = projectPage.projects.find(item => item.id === projectId);
  const routeKey = routeHref(route);
  // Choosing an inbox item stays on the inbox screen, so its loaded page and position survive.
  const viewKey = route.page === "inbox" ? "#inbox" : routeKey;
  const navigate: Navigate = next => {
    const hash = routeHref(next);
    if (window.location.hash !== hash) history.pushState(null, "", hash);
    moveFocus.current = true;
    setRoute(next);
  };

  useEffect(() => {
    const update = () => {
      moveFocus.current = true;
      setRoute(parseRoute(window.location.hash));
    };
    window.addEventListener("hashchange", update);
    window.addEventListener("popstate", update);
    return () => {
      window.removeEventListener("hashchange", update);
      window.removeEventListener("popstate", update);
      read.current?.abort();
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    async function verifySession() {
      if (pending || document.visibilityState !== "visible" || !navigator.onLine) return;
      pending = true;
      try { await session.api.me(controller.signal); }
      catch { /* OwnerApi expires definitive identity denials; transient failures do not end the session. */ }
      finally { pending = false; }
    }
    document.addEventListener("visibilitychange", verifySession);
    window.addEventListener("online", verifySession);
    return () => {
      controller.abort();
      document.removeEventListener("visibilitychange", verifySession);
      window.removeEventListener("online", verifySession);
    };
  }, [session.api]);

  useEffect(() => {
    document.title = title[route.page] + " · Buddy Signal Desk";
    if (moveFocus.current) {
      moveFocus.current = false;
      main.current?.focus({ preventScroll: true });
      window.scrollTo({ top: 0, behavior: "instant" });
    }
  }, [routeKey, route.page, projectId]);

  function follow(event: MouseEvent<HTMLAnchorElement>, next: OwnerRoute) {
    if (event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    navigate(next);
  }

  async function loadProjects() {
    if (!projectPage.cursor || read.current) return;
    const controller = new AbortController();
    read.current = controller;
    setMore("loading");
    try {
      const page = await session.api.projects(projectPage.cursor, controller.signal);
      if (!controller.signal.aborted) {
        setProjectPage((old) => {
          const available = new Map([...old.projects, ...page.items].map(item => [item.id, item]));
          return { projects: [...available.values()], cursor: page.next_cursor };
        });
        setMore("idle");
      }
    } catch {
      if (!controller.signal.aborted) setMore("error");
    } finally {
      if (read.current === controller) read.current = null;
    }
  }

  return <div className="desk-layout">
    <a className="skip-link" href="#desk-main" onClick={event => { event.preventDefault(); main.current?.focus(); }}>Skip to main content</a>
    <aside className="rail">
      <div className="rail-top">
        <a className="brand-link" href="#desk" onClick={event => follow(event, { page: "desk" })} aria-label="Buddy Signal Desk, home"><Brand /></a>
        <button className="signout" type="button" aria-label="Sign out" onClick={onSignOut}><Icon kind="log-out" /><span>Sign out</span></button>
      </div>
      <p className="rail-label mono">WORKSPACE</p>
      <nav aria-label="Workspace" className="workspace-nav">
        {links.map(({ route: link, label, icon }) => {
          const active = link.page === route.page || (link.page === "goals" && ["goal", "question", "approval"].includes(route.page));
          return <a key={link.page} href={routeHref(link)} aria-current={active ? "page" : undefined} onClick={event => follow(event, link)}>
            <Icon kind={icon} /><span>{label}</span>{active && <span className="rail-indicator" aria-hidden="true" />}
          </a>;
        })}
      </nav>
      <div className="rail-footer">
        <span><span className="status-dot" /> Local fixture</span>
        <small>No live integrations</small>
      </div>
    </aside>
    <div className="work-area">
      <header className="work-header">
        <p className="breadcrumb"><span>Owner workspace</span><span aria-hidden="true">/</span><strong>{title[route.page]}</strong></p>
        <div className="scope-control">
          <label htmlFor="workspace-project">Project</label>
          <select id="workspace-project" title={project?.name} value={projectId} disabled={!projectPage.projects.length}
            onChange={event => { setProjectId(event.target.value); navigate({ page: "desk" }); }}>
            {projectPage.projects.length === 0 && <option value="">No assigned project</option>}
            {projectPage.projects.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
          {projectPage.cursor && <button type="button" className="btn compact" onClick={() => void loadProjects()} disabled={more === "loading"}>
            {more === "loading" ? "Loading…" : "More projects"}
          </button>}
        </div>
      </header>
      <main id="desk-main" tabIndex={-1} ref={main} className="desk-main">
        {more === "error" && <p className="notice notice-risk" role="alert">Could not load more projects. Try again from the project switcher.</p>}
        {project ? <div className="view-transition" data-page={route.page} key={project.id + ":" + viewKey}>
          {route.page === "desk" && <svg className="desk-circuit" viewBox="0 0 450 220" fill="none" aria-hidden="true">
            <path className="trace-faint" d="M53 211h96l48-55h107l49-53h95M92 70h109l46-52h90" />
            <path pathLength="1" className="signal-route" d="M9 160h78l54-56h121l50-53h134" />
            <circle cx="9" cy="160" r="4" /><circle cx="53" cy="211" r="4" /><circle cx="92" cy="70" r="4" />
          </svg>}
          {route.page === "notifications"
            ? <Notifications api={session.api} project={project} navigate={navigate} />
            : <OwnerScreens api={session.api} route={route} project={project} navigate={navigate} />}
        </div> : <section className="panel empty"><h1>No projects assigned</h1><p>This owner does not have access to a Buddy project. No goal or inbox data was loaded.</p></section>}
      </main>
    </div>
  </div>;
}

export default function App() {
  const [{ session, expired }, setConnection] = useState<{ session: Session | null; expired: boolean }>({ session: null, expired: false });
  useEffect(() => {
    if (expired) {
      history.replaceState(null, "", "#desk");
      document.title = "Buddy · Signal Desk";
    }
  }, [expired]);
  return session
    ? <Shell session={session} onSignOut={() => {
      session.api.endSession();
      history.replaceState(null, "", "#desk");
      setConnection({ session: null, expired: false });
      document.title = "Buddy · Signal Desk";
    }} />
    : <SignIn expired={expired} onConnected={active => setConnection({ session: active, expired: false })}
      onIdentityDenied={api => setConnection(old => old.session?.api === api ? { session: null, expired: true } : old)} />;
}
