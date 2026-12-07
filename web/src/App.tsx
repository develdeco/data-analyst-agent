import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage, ROLE_CONFLICT_EVENT, setExpectedRole } from "./api/client";
import type { Role, Session } from "./api/types";
import { ErrorBanner, Spinner } from "./components/basics";
import { ROLE_LABEL, describeRole } from "./lib/format";
import { AskScreen } from "./screens/Ask";
import { LoginScreen } from "./screens/Login";
import { ReportsScreen } from "./screens/Reports";
import { ReviewScreen } from "./screens/Review";
import { SessionContext, type SessionState } from "./session";

type Tab = "ask" | "reports" | "review";
const TABS: { id: Tab; label: string }[] = [
  { id: "ask", label: "Ask" },
  { id: "reports", label: "Reports" },
  { id: "review", label: "Review" },
];

function tabFromHash(): Tab {
  const m = /^#\/(ask|reports|review)/.exec(window.location.hash);
  return (m?.[1] as Tab | undefined) ?? "ask";
}

function useTab(): [Tab, (t: Tab) => void] {
  const [tab, setTab] = useState<Tab>(tabFromHash);
  useEffect(() => {
    const on = () => setTab(tabFromHash());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return [
    tab,
    (t) => {
      window.location.hash = `#/${t}`;
    },
  ];
}

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // One place sets the session, so the role sent with requests always matches the one shown.
  const applySession = useCallback((s: Session) => {
    setExpectedRole(s.role);
    setSession(s);
  }, []);

  useEffect(() => {
    api<Session>("/api/session")
      .then(applySession)
      .catch((e: unknown) => setError(errorMessage(e)));
  }, [applySession]);

  // The session cookie is shared by every tab: pick up a role switched or cleared elsewhere
  // when this tab regains focus, and when a request is refused because of it.
  const current = useRef<Session | null>(null);
  current.current = session;
  useEffect(() => {
    const resync = () => {
      api<Session>("/api/session")
        .then((s) => {
          const before = current.current;
          if (before && (s.role !== before.role || s.user_name !== before.user_name)) {
            setNotice(
              s.role
                ? `The role was changed in another tab. Now viewing as ${ROLE_LABEL[s.role] ?? s.role}.`
                : "You were logged out in another tab.",
            );
            applySession(s);
          }
        })
        .catch(() => undefined);
    };
    const onVisible = () => {
      if (document.visibilityState === "visible") resync();
    };
    window.addEventListener(ROLE_CONFLICT_EVENT, resync);
    window.addEventListener("focus", resync);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.removeEventListener(ROLE_CONFLICT_EVENT, resync);
      window.removeEventListener("focus", resync);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [applySession]);

  const login = useCallback(
    async (userName: string, role: Role) => {
      setNotice(null);
      applySession(
        await api<Session>("/api/session", {
          method: "POST",
          body: JSON.stringify({ user_name: userName, role }),
        }),
      );
    },
    [applySession],
  );

  if (error) {
    return (
      <main className="center-page">
        <ErrorBanner title="The analyst service is not reachable">{error}</ErrorBanner>
      </main>
    );
  }
  if (!session) {
    return (
      <main className="center-page">
        <Spinner label="Loading" />
      </main>
    );
  }
  if (!session.role || !session.user_name) {
    return (
      <LoginScreen
        roles={session.roles}
        initialName={session.user_name}
        modelNotice={session.model_notice ?? null}
        onLogin={login}
      />
    );
  }
  const state: SessionState = {
    userName: session.user_name,
    role: session.role,
    roles: session.roles,
  };
  return (
    <SessionContext.Provider value={state}>
      <Shell
        state={state}
        notice={notice}
        modelNotice={session.model_notice ?? null}
        onSwitchRole={(r) => login(state.userName, r)}
        onLogout={async () => {
          await api("/api/session", { method: "DELETE" });
          // threads belong to the person who started them, not to the tab
          for (const k of Object.keys(sessionStorage)) {
            if (k.startsWith("analyst.thread.")) sessionStorage.removeItem(k);
          }
          setNotice(null);
          applySession({ ...session, user_name: null, role: null });
        }}
      />
    </SessionContext.Provider>
  );
}

function Shell({
  state,
  notice,
  modelNotice,
  onSwitchRole,
  onLogout,
}: {
  state: SessionState;
  notice: string | null;
  modelNotice: string | null;
  onSwitchRole: (r: Role) => Promise<void>;
  onLogout: () => Promise<void>;
}) {
  const [tab, setTab] = useTab();
  const [switchError, setSwitchError] = useState<string | null>(null);

  return (
    <div className={`app role-${state.role}`}>
      <header className="topbar">
        <div className="brand">Lumenkin Analyst</div>
        <nav aria-label="Screens" className="tabs">
          {TABS.map((t) => (
            <a
              key={t.id}
              href={`#/${t.id}`}
              className={tab === t.id ? "tab active" : "tab"}
              aria-current={tab === t.id ? "page" : undefined}
              onClick={(e) => {
                e.preventDefault();
                setTab(t.id);
              }}
            >
              {t.label}
            </a>
          ))}
        </nav>
        <div className="who">
          <fieldset className="role-switch">
            <legend className="sr-only">Active role</legend>
            {(Object.keys(state.roles) as Role[]).map((r) => (
              <label key={r} className={r === state.role ? "role-opt on" : "role-opt"}>
                <input
                  type="radio"
                  name="role"
                  value={r}
                  checked={r === state.role}
                  onChange={() => {
                    setSwitchError(null);
                    onSwitchRole(r).catch((e: unknown) => setSwitchError(errorMessage(e)));
                  }}
                />
                {ROLE_LABEL[r] ?? r}
              </label>
            ))}
          </fieldset>
          <span className="user" title={state.roles[state.role]}>
            {state.userName}
          </span>
          <button type="button" className="btn btn-small btn-quiet" onClick={() => void onLogout()}>
            Log out
          </button>
        </div>
      </header>
      <div className="role-banner" role="status">
        Viewing data as <strong>{ROLE_LABEL[state.role] ?? state.role}</strong>.{" "}
        <span>{describeRole(state.roles[state.role] ?? "")}</span>
      </div>
      {modelNotice && (
        <div className="mode-banner" role="note">
          {modelNotice}
        </div>
      )}
      {notice && (
        <div className="banner tone-warn" role="status">
          {notice}
        </div>
      )}
      {switchError && <ErrorBanner>{switchError}</ErrorBanner>}
      {/* Keyed by role: switching roles starts fresh threads and drops every cached result. */}
      <div key={state.role} className="screens">
        <div hidden={tab !== "ask"}>
          <AskScreen />
        </div>
        <div hidden={tab !== "reports"}>
          <ReportsScreen />
        </div>
        <div hidden={tab !== "review"}>
          <ReviewScreen active={tab === "review"} />
        </div>
      </div>
    </div>
  );
}
